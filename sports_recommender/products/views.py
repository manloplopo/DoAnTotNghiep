import csv

from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.db.models.functions import Coalesce
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from . import chatbot
from .recommendation.trending import restock_payload
import re
from django.contrib import messages
from django.db import transaction
from django.urls import reverse
from .models import (
    CartItem, Category, Order, OrderDetail, Product, StockMovement, UserInteraction, UserProfile,
)
from .recommendation.collaborative import get_cf_similar_products
from .recommendation.content_based import get_similar_products
from .recommendation.hybrid import get_hybrid_recommendations, get_home_recommendations
from .session_user import get_session_user
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from .recommendation.hybrid import get_hybrid_recommendations_with_reason
from django.http import JsonResponse
from django.contrib.auth.models import User
from django.db.models import Sum
from django.conf import settings
from django.http import Http404
from django.utils.http import url_has_allowed_host_and_scheme
from .decorators import login_required_session, role_required
from django.utils import timezone
from . import payments
from .data_io import (
    COLUMN_HELP, ImportFileError, apply_import, build_response, orders_sheet,
    parse_date, products_sheet, read_table, revenue_sheets, stock_sheet,
    template_sheets, validate_row,
)

import hmac
import io
import json

import segno
from django.views.decorators.csrf import csrf_exempt

from .iot import ScanError, dashboard_data, process_scan


PAGE_SIZE = 12


@login_required_session
def my_cart(request):
    """Trang giỏ hàng: danh sách CartItem, tổng tiền, gợi ý mua kèm."""
    user = get_session_user(request)

    cart_items = list(CartItem.objects.filter(user=user).select_related("product"))
    total_amount = sum(item.subtotal for item in cart_items)
    total_quantity = sum(item.quantity for item in cart_items)


    # Gợi ý kèm theo dựa trên món đầu tiên trong giỏ
    cart_recommendations = []
    if cart_items:
        cart_ids = {item.product_id for item in cart_items}
        recs = get_hybrid_recommendations(cart_items[0].product_id, top_n=4, w=0.5)
        for pid, _score in recs:
            if pid not in cart_ids:
                p = Product.objects.filter(id=pid).first()
                if p:
                    cart_recommendations.append(p)

    return render(request, "products/cart.html", {
        "cart_items": cart_items,
        "total_amount": total_amount,
        "total_quantity": total_quantity,
        "cart_recommendations": cart_recommendations,
    })



class OutOfStockError(Exception):
    """Không đủ tồn kho hoặc giỏ hàng không hợp lệ khi đặt hàng."""
def _parse_qty(raw, default=1):
    try:
        return max(int(raw), 1)
    except (TypeError, ValueError):
        return default


def _add_to_cart_logic(user, product, size, qty=1):
    """Thêm qty sản phẩm vào giỏ. Trả về (True, "") hoặc (False, thông báo lỗi)."""
    qty = max(int(qty or 1), 1)
    size = (size or "").strip()
    sizes = product.size_list()
    if sizes and size not in sizes:
        return False, "Vui lòng chọn size hợp lệ."
    if not sizes:
        size = ""

    if product.stock <= 0:
        return False, "Sản phẩm đã hết hàng."
    in_cart = CartItem.objects.filter(user=user, product=product).aggregate(
        total=Sum("quantity"))["total"] or 0
    if in_cart + qty > product.stock:
        con_lai = max(product.stock - in_cart, 0)
        return False, (f"Chỉ còn {product.stock} sản phẩm trong kho"
                       + (f" (bạn đã có {in_cart} trong giỏ, thêm tối đa {con_lai})." if in_cart else "."))

    item, created = CartItem.objects.get_or_create(
        user=user, product=product, size=size, defaults={"quantity": qty})
    if not created:
        item.quantity += qty
        item.save(update_fields=["quantity"])

    if not UserInteraction.objects.filter(user=user, product=product, action="cart").exists():
        UserInteraction.objects.create(user=user, product=product, action="cart")
    return True, ""

@require_POST
@login_required_session
def add_to_cart(request, product_id):
    product = get_object_or_404(Product, id=product_id)
    user = get_session_user(request)
    is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"

    ok, message = _add_to_cart_logic(user, product, request.POST.get("size", ""))
    if not ok:
        if is_ajax:
            return JsonResponse({"status": "error", "message": message}, status=400)
        messages.error(request, message)
        return redirect("products:product_detail", product_id=product.id)

    if is_ajax:
        return JsonResponse({"status": "success", "action": "cart"})
    return redirect("products:product_detail", product_id=product.id)

    # Kiểm tra size
    size = request.POST.get("size", "").strip()
    sizes = product.size_list()
    if sizes and size not in sizes:
        return fail("Vui lòng chọn size hợp lệ.")
    if not sizes:
        size = ""

    # Kiểm tra tồn kho (tính tổng số lượng của sản phẩm này ở mọi size trong giỏ)
    if product.stock <= 0:
        return fail("Sản phẩm đã hết hàng.")
    in_cart = CartItem.objects.filter(user=user, product=product).aggregate(
        total=Sum("quantity"))["total"] or 0
    if in_cart + 1 > product.stock:
        return fail(f"Chỉ còn {product.stock} sản phẩm trong kho.")

    item, created = CartItem.objects.get_or_create(user=user, product=product, size=size)
    if not created:
        item.quantity += 1
        item.save(update_fields=["quantity"])

    # Ghi tín hiệu cho hệ gợi ý đúng 1 lần (không cộng dồn mỗi lần bấm)
    if not UserInteraction.objects.filter(user=user, product=product, action="cart").exists():
        UserInteraction.objects.create(user=user, product=product, action="cart")

    if is_ajax:
        return JsonResponse({"status": "success", "action": "cart"})
    return redirect("products:product_detail", product_id=product.id)


@require_POST
@login_required_session
def update_cart_quantity(request, item_id):
    user = get_session_user(request)
    item = get_object_or_404(CartItem.objects.select_related("product"), user=user, id=item_id)

    try:
        qty = int(request.POST.get("quantity", item.quantity))
    except (TypeError, ValueError):
        qty = item.quantity

    if qty <= 0:
        item.delete()
    else:
        others = CartItem.objects.filter(user=user, product=item.product).exclude(
            id=item.id).aggregate(total=Sum("quantity"))["total"] or 0
        max_qty = item.product.stock - others
        if max_qty <= 0:
            item.delete()
            messages.warning(request, f"“{item.product.name}” đã hết hàng nên được bỏ khỏi giỏ.")
        else:
            if qty > max_qty:
                messages.warning(request, f"Chỉ còn {max_qty} sản phẩm “{item.product.name}” trong kho.")
            item.quantity = min(qty, max_qty)
            item.save(update_fields=["quantity"])
    return redirect("products:my_cart")


@require_POST
@login_required_session
def remove_from_cart(request, item_id):
    user = get_session_user(request)
    CartItem.objects.filter(user=user, id=item_id).delete()
    return redirect("products:my_cart")

def switch_user(request):
    """Chỉ dùng khi DEBUG để demo cá nhân hóa."""
    if not settings.DEBUG:
        raise Http404

    username = request.GET.get("username", "")
    next_url = request.GET.get("next", "/")
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        next_url = "/"

    if username == "guest":
        request.session.flush()
    elif username:
        user, _ = User.objects.get_or_create(username=username)
        request.session["demo_username"] = user.username

    return redirect(next_url)

@role_required("staff", "admin")
def api_compare_hybrid(request, product_id):
    """API tính toán nhanh điểm Hybrid khi kéo thanh trượt w."""
    try:
        w = float(request.GET.get("w", 0.5))
    except ValueError:
        w = 0.5
    w = max(0.0, min(1.0, w))

    hybrid_raw = get_hybrid_recommendations(product_id, top_n=5, w=w)
    hybrid_max = max((s for _p, s in hybrid_raw), default=0) or 1

    results = []
    for pid, score in hybrid_raw:
        prod = Product.objects.get(id=pid)
        results.append({
            "id": prod.id,
            "name": prod.name,
            "brand": prod.brand,
            "sport": prod.get_sport_display(),
            "score": round(score / hybrid_max * 100)
        })

    return JsonResponse({
        "status": "success",
        "w_percent": round(w * 100),
        "results": results
    })


# ===================== TRANG CHỦ =====================

# Nội dung khu "Ưu đãi" trên trang chủ. Hiện chưa có model khuyến mãi nên sửa trực tiếp tại đây.
# Thay bằng chương trình thật của shop (tối đa 2 mục); để danh sách rỗng thì ẩn cả khu.
HOME_PROMOS = [
    {
        "title": "Đổi trả dễ dàng",
        "text": "Xem điều kiện đổi trả trước khi đặt hàng.",
        "cta": "Xem chính sách",
        "slug": "chinh-sach-doi-tra",
    },
]


def _to_products(items):
    """Chuẩn hóa kết quả của hệ gợi ý (Product, id, hoặc tuple (product/id, ...)) thành list Product."""
    ordered = []
    for it in items or []:
        if isinstance(it, (tuple, list)) and it:
            it = it[0]
        if isinstance(it, dict):
            it = it.get("product") or it.get("id")
        if isinstance(it, (Product, int)):
            ordered.append(it)
    by_id = Product.objects.in_bulk([x for x in ordered if isinstance(x, int)])
    return [x if isinstance(x, Product) else by_id[x]
            for x in ordered if isinstance(x, Product) or x in by_id]


def home(request):
    user = get_session_user(request)
    has_history = bool(user and UserInteraction.objects.filter(user=user).exists())
    ai_recs = _to_products(get_home_recommendations(user, top_n=8, w=0.7))

    # Bán chạy: tổng số lượng trong các đơn chưa hủy; chưa đủ dữ liệu thì dùng lượt tương tác
    in_stock = Product.objects.filter(stock__gt=0)
    bestsellers = list(
        in_stock.annotate(sold=Sum("order_items__quantity",
                                   filter=~Q(order_items__order__status="cancelled")))
        .filter(sold__gt=0).order_by("-sold")[:8]
    )
    has_sales = len(bestsellers) >= 4
    if len(bestsellers) < 8:
        have = [p.id for p in bestsellers]
        bestsellers += list(
            in_stock.exclude(id__in=have).annotate(n=Count("interactions"))
            .order_by("-n", "-created_at")[: 8 - len(bestsellers)]
        )

    # Mới cập nhật: theo lần sửa thông tin gần nhất (không tính nhập/xuất kho)
    new_products = list(
        Product.objects.annotate(last_update=Coalesce("info_updated_at", "created_at"))
        .order_by("-last_update")[:8]
    )

    # Ô danh mục theo môn (bỏ "Khác"), lấy ảnh của một sản phẩm có ảnh trong môn đó
    counts = dict(Product.objects.values_list("sport").annotate(n=Count("id")))
    sport_tiles = []
    for code, name in Product.SPORT_CHOICES:
        if code == "khac":
            continue
        img = (Product.objects.filter(sport=code).exclude(image_url="")
               .values_list("image_url", flat=True).first())
        sport_tiles.append({"code": code, "name": name, "count": counts.get(code, 0), "image_url": img})

    # Sản phẩm trên banner: ưu tiên món có ảnh
    hero_product = None
    if bestsellers:
        hero_product = next((p for p in bestsellers if p.image_url), bestsellers[0])

    brands = (Product.objects.exclude(brand="").values("brand")
              .annotate(n=Count("id")).order_by("-n", "brand")[:12])

    promos = [dict(p, url=reverse("products:info_page", args=[p["slug"]])) for p in HOME_PROMOS]

    return render(request, "products/home.html", {
        "hero_product": hero_product,
        "sport_tiles": sport_tiles,
        "bestsellers": bestsellers,
        "has_sales": has_sales,
        "best_badge": "Bán chạy" if has_sales else "",
        "ai_recs": ai_recs,
        "home_personalized": has_history,
        "is_guest": user is None,
        "promos": promos,
        "new_products": new_products,
        "brands": brands,
    })


def product_list(request):
    selected_sport = request.GET.get("sport", "")
    query = request.GET.get("q", "").strip()
    sort = request.GET.get("sort", "")
    min_price = request.GET.get("min_price", "")
    max_price = request.GET.get("max_price", "")
    selected_category = request.GET.get("category", "")
    selected_brand = request.GET.get("brand", "").strip()

    user = get_session_user(request)
    home_recs = get_home_recommendations(user, top_n=4, w=0.5)
    has_history = bool(user and UserInteraction.objects.filter(user=user).exists())

    products = Product.objects.all()
    if selected_sport:
        products = products.filter(sport=selected_sport)
    if selected_category.isdigit():
        products = products.filter(category_id=int(selected_category))
    if selected_brand:
        products = products.filter(brand__iexact=selected_brand)
    if query:
        products = products.filter(name__icontains=query)
    
    # Lọc theo khoảng giá
    if min_price.isdigit():
        products = products.filter(price__gte=int(min_price))
    if max_price.isdigit():
        products = products.filter(price__lte=int(max_price))

    if sort == "price_asc":
        products = products.order_by("price")
    elif sort == "price_desc":
        products = products.order_by("-price")
    else:
        products = products.order_by("sport", "name")

    paginator = Paginator(products, PAGE_SIZE)
    page_number = request.GET.get("page", 1)
    page_obj = paginator.get_page(page_number)

    extra_params = request.GET.copy()
    extra_params.pop("page", None)
    querystring = extra_params.urlencode()

    return render(request, "products/product_list.html", {
        "page_obj": page_obj,
        "sport_choices": Product.SPORT_CHOICES,
        "selected_sport": selected_sport,
        "query": query,
        "sort": sort,
        "min_price": min_price,
        "max_price": max_price,
        "querystring": querystring,
        "total_count": paginator.count,
        "home_recs": home_recs,
        "home_personalized": has_history,
        "categories": Category.objects.all(),
        "selected_category": selected_category,
        "selected_brand": selected_brand,
    })


def product_detail(request, product_id):
    product = get_object_or_404(Product, id=product_id)
    user = get_session_user(request)

    # Chỉ ghi nhận hành vi khi đã đăng nhập
    if user:
        UserInteraction.objects.get_or_create(user=user, product=product, action="view")
        is_favorited = UserInteraction.objects.filter(
            user=user, product=product, action="favorite").exists()
        existing_rating = UserInteraction.objects.filter(
            user=user, product=product, action="rating").first()
    else:
        is_favorited = False
        existing_rating = None

    # Lấy danh sách gợi ý kèm lý do trực quan
    recommended_products = get_hybrid_recommendations_with_reason(product.id, top_n=8, w=0.7)

    # Nếu chưa đủ dữ liệu (Cold-start), fallback sang sản phẩm cùng môn thể thao
    if not recommended_products:
        same_sport_products = Product.objects.filter(sport=product.sport).exclude(id=product.id)[:4]
        recommended_products = [
            (p, 60, "Cùng danh mục môn thể thao") for p in same_sport_products
        ]

    return render(request, "products/product_detail.html", {
        "product": product,
        "recommended_products": recommended_products,
        "is_favorited": is_favorited,
        "current_rating": existing_rating.rating_value if existing_rating else 0,
        "rating_range": range(1, 6),
    })


@require_POST
@login_required_session
def toggle_favorite(request, product_id):
    product = get_object_or_404(Product, id=product_id)
    user = get_session_user(request)
    existing = UserInteraction.objects.filter(user=user, product=product, action="favorite")
    if existing.exists():
        existing.delete()
    else:
        UserInteraction.objects.create(user=user, product=product, action="favorite")

    next_url = request.POST.get("next", "")
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect("products:product_detail", product_id=product.id)


@require_POST
@login_required_session
def submit_rating(request, product_id):
    product = get_object_or_404(Product, id=product_id)
    user = get_session_user(request)
    if not OrderDetail.objects.filter(
            order__user=user, order__status="completed", product=product).exists():
        messages.error(request, "Bạn cần mua và nhận hàng trước khi đánh giá.")
        return redirect("products:product_detail", product_id=product.id)
    try:
        value = int(request.POST.get("rating_value", 0))
    except ValueError:
        value = 0
    if 1 <= value <= 5:
        UserInteraction.objects.update_or_create(
            user=user, product=product, action="rating", defaults={"rating_value": value})
    return redirect("products:product_detail", product_id=product.id)

@role_required("staff", "admin")
def compare_algorithms(request, product_id):
    product = get_object_or_404(Product, id=product_id)

    try:
        w = float(request.GET.get("w", 0.5))
    except ValueError:
        w = 0.5
    w = max(0.0, min(1.0, w))

    cbf_raw = get_similar_products(product_id, top_n=5)
    cbf_results = [
        {"product": Product.objects.get(id=pid), "score": round(score * 100)}
        for pid, _name, _sport, score in cbf_raw
    ]

    cf_raw = get_cf_similar_products(product_id, top_n=5)
    cf_max = max((s for _p, s in cf_raw), default=0) or 1
    cf_results = [
        {"product": Product.objects.get(id=pid), "score": round(score / cf_max * 100)}
        for pid, score in cf_raw
    ]

    hybrid_raw = get_hybrid_recommendations(product_id, top_n=5, w=w)
    hybrid_max = max((s for _p, s in hybrid_raw), default=0) or 1
    hybrid_results = [
        {"product": Product.objects.get(id=pid), "score": round(score / hybrid_max * 100)}
        for pid, score in hybrid_raw
    ]

    return render(request, "products/compare.html", {
        "product": product,
        "w": w,
        "w_percent": round(w * 100),
        "cbf_results": cbf_results,
        "cf_results": cf_results,
        "hybrid_results": hybrid_results,
        "all_products": Product.objects.all().order_by("name")[:300],
    })


@role_required("staff", "admin")
def export_products_csv(request):
    """Xuất dữ liệu sản phẩm ra file CSV — đáp ứng yêu cầu "nhập/xuất dữ
    liệu" đã ghi trong đề cương. Giữ nguyên bộ lọc/tìm kiếm đang áp dụng
    trên trang danh sách (nếu có) để người dùng xuất đúng tập đang xem.
    """
    selected_sport = request.GET.get("sport", "")
    query = request.GET.get("q", "").strip()

    products = Product.objects.all()
    if selected_sport:
        products = products.filter(sport=selected_sport)
    if query:
        products = products.filter(name__icontains=query)

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="products_export.csv"'
    response.write("\ufeff")  # BOM để Excel hiển thị đúng tiếng Việt có dấu

    writer = csv.writer(response)
    writer.writerow(["id", "name", "sport", "brand", "price", "description"])
    for p in products.order_by("id"):
        writer.writerow([p.id, p.name, p.sport, p.brand, p.price, p.description])

    return response






@require_POST
@login_required_session
def purchase_product(request, product_id):
    """'Mua ngay': thêm sản phẩm vào giỏ rồi chuyển tới trang thanh toán."""
    product = get_object_or_404(Product, id=product_id)
    user = get_session_user(request)
    is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"

    ok, message = _add_to_cart_logic(
        user, product, request.POST.get("size", ""), _parse_qty(request.POST.get("quantity")))
    if not ok:
        if is_ajax:
            return JsonResponse({"status": "error", "message": message}, status=400)
        messages.error(request, message)
        return redirect("products:product_detail", product_id=product.id)

    checkout_url = reverse("products:checkout")
    if is_ajax:
        return JsonResponse({"status": "success", "action": "purchase", "redirect": checkout_url})
    return redirect(checkout_url)


def _create_order_from_cart(user, customer_name, phone, address, payment_method):
    """Tạo đơn từ giỏ hàng trong MỘT giao dịch: khóa dòng sản phẩm, kiểm tra
    tồn kho, tạo Order/OrderDetail, trừ kho, ghi nhật ký kho, xóa giỏ.
    Có lỗi bất kỳ thì toàn bộ được rollback."""
    with transaction.atomic():
        cart_items = list(CartItem.objects.filter(user=user).select_related("product"))
        if not cart_items:
            raise OutOfStockError("Giỏ hàng đang trống.")

        # Khóa các dòng sản phẩm (sắp theo id để tránh deadlock).
        # Lưu ý: khóa dòng có hiệu lực trên SQL Server; SQLite bỏ qua.
        product_ids = sorted({i.product_id for i in cart_items})
        locked = {
            p.id: p for p in
            Product.objects.select_for_update().filter(id__in=product_ids).order_by("id")
        }

        # Tổng số lượng cần cho mỗi sản phẩm (cộng mọi size)
        need = {}
        for item in cart_items:
            need[item.product_id] = need.get(item.product_id, 0) + item.quantity
        for pid, qty in need.items():
            p = locked[pid]
            if p.stock < qty:
                raise OutOfStockError(
                    f"'{p.name}' chỉ còn {p.stock} sản phẩm, vui lòng giảm số lượng trong giỏ."
                )

        total = sum(locked[i.product_id].price * i.quantity for i in cart_items)
        order = Order.objects.create(
            user=user, customer_name=customer_name, phone=phone,
            shipping_address=address, payment_method=payment_method,
            total_amount=total, status="pending",
        )
        for item in cart_items:
            p = locked[item.product_id]
            OrderDetail.objects.create(
                order=order, product=p, quantity=item.quantity,
                size=item.size, price=p.price,
            )

        for pid, qty in need.items():
            p = locked[pid]
            p.stock -= qty
            p.save(update_fields=["stock", "updated_at"])
            StockMovement.objects.create(
                product=p, change=-qty, reason="sale",
                note=f"Đơn hàng #{order.id}", created_by=user,
            )
            # Tín hiệu "mua" cho hệ gợi ý, đúng 1 lần cho mỗi cặp người dùng - sản phẩm
            if not UserInteraction.objects.filter(user=user, product=p, action="purchase").exists():
                UserInteraction.objects.create(user=user, product=p, action="purchase")

        CartItem.objects.filter(user=user).delete()
        transaction.on_commit(lambda: payments.send_order_email(order, "placed"))
    return order


def _remember_profile(user, form):
    """Lưu họ tên, SĐT, địa chỉ vào hồ sơ nếu hồ sơ còn trống (điền sẵn lần sau)."""
    profile, _ = UserProfile.objects.get_or_create(user=user)
    changed = []
    if not profile.full_name:
        profile.full_name = form["customer_name"]
        changed.append("full_name")
    if not profile.phone:
        profile.phone = form["phone"]
        changed.append("phone")
    if not profile.address:
        profile.address = form["shipping_address"]
        changed.append("address")
    if changed:
        profile.save(update_fields=changed + ["updated_at"])


@login_required_session
def checkout(request):
    user = get_session_user(request)
    cart_items = list(CartItem.objects.filter(user=user).select_related("product"))
    if not cart_items:
        messages.info(request, "Giỏ hàng đang trống, hãy chọn sản phẩm trước.")
        return redirect("products:my_cart")

    profile = getattr(user, "profile", None)
    form = {
        "customer_name": (profile.full_name if profile else "") or user.get_full_name(),
        "phone": profile.phone if profile else "",
        "shipping_address": profile.address if profile else "",
        "payment_method": "cod",
    }
    errors = []

    if request.method == "POST":
        form = {
            "customer_name": request.POST.get("customer_name", "").strip(),
            "phone": request.POST.get("phone", "").replace(" ", ""),
            "shipping_address": request.POST.get("shipping_address", "").strip(),
            "payment_method": request.POST.get("payment_method", "cod"),
        }
        if not form["customer_name"]:
            errors.append("Vui lòng nhập họ tên người nhận.")
        if not re.fullmatch(r"(0\d{9,10}|\+84\d{9})", form["phone"]):
            errors.append("Số điện thoại không hợp lệ (ví dụ 0912345678).")
        if len(form["shipping_address"]) < 10:
            errors.append("Vui lòng nhập địa chỉ nhận hàng đầy đủ.")
        if form["payment_method"] not in dict(Order.PAYMENT_CHOICES):
            errors.append("Phương thức thanh toán không hợp lệ.")

        if not errors:
            try:
                order = _create_order_from_cart(
                    user, form["customer_name"], form["phone"],
                    form["shipping_address"], form["payment_method"],
                )
            except OutOfStockError as exc:
                errors.append(str(exc))
            else:
                _remember_profile(user, form)
                messages.success(request, f"Đặt hàng thành công! Mã đơn #{order.id}.")
                return redirect("products:order_detail", order_id=order.id)

    return render(request, "products/checkout.html", {
        "cart_items": cart_items,
        "total_amount": sum(i.subtotal for i in cart_items),
        "form": form,
        "errors": errors,
        "payment_choices": Order.PAYMENT_CHOICES,
    })


@login_required_session
def my_orders(request):
    user = get_session_user(request)
    orders = Order.objects.filter(user=user).prefetch_related("items__product")
    return render(request, "products/my_orders.html", {"orders": orders})


@login_required_session
def order_detail(request, order_id):
    user = get_session_user(request)
    order = get_object_or_404(
        Order.objects.prefetch_related("items__product"), id=order_id, user=user)
    transfer = payments.transfer_info(order) if order.is_awaiting_transfer else None
    return render(request, "products/order_detail.html", {"order": order, "transfer": transfer})


ORDER_TRANSITIONS = {
    "pending": ["confirmed", "cancelled"],
    "confirmed": ["shipping", "cancelled"],
    "shipping": ["completed", "cancelled"],
    "completed": [],
    "cancelled": [],
}


def _cancel_order_and_restore(order, actor):
    """Hủy đơn và hoàn tồn kho. Phải gọi BÊN TRONG transaction.atomic(),
    với đơn đã được khóa (select_for_update)."""
    restore = {}
    for item in order.items.all():
        restore[item.product_id] = restore.get(item.product_id, 0) + item.quantity

    locked = {
        p.id: p for p in
        Product.objects.select_for_update().filter(id__in=sorted(restore)).order_by("id")
    }
    for pid, qty in restore.items():
        p = locked[pid]
        p.stock += qty
        p.save(update_fields=["stock", "updated_at"])
        StockMovement.objects.create(
            product=p, change=qty, reason="adjust",
            note=f"Hủy đơn hàng #{order.id}", created_by=actor,
        )
    order.status = "cancelled"
    fields = ["status", "updated_at"]
    if order.payment_status == "paid":          # đã thu tiền -> cần hoàn lại cho khách
        order.payment_status = "refund_due"
        fields.append("payment_status")
    order.save(update_fields=fields)


@require_POST
@login_required_session
def cancel_order(request, order_id):
    """Khách hủy đơn đang chờ xử lý: hoàn lại tồn kho và ghi nhật ký kho."""
    user = get_session_user(request)
    with transaction.atomic():
        order = get_object_or_404(
            Order.objects.select_for_update().filter(user=user), id=order_id)
        if order.status != "pending":
            messages.error(request, "Chỉ hủy được đơn đang ở trạng thái chờ xử lý.")
            return redirect("products:order_detail", order_id=order.id)
        _cancel_order_and_restore(order, user)

    messages.success(request, f"Đã hủy đơn hàng #{order.id}.")
    return redirect("products:order_detail", order_id=order.id)


@role_required("staff", "admin")
def staff_orders(request):
    status = request.GET.get("status", "")
    q = request.GET.get("q", "").strip()

    orders = Order.objects.select_related("user")
    if status in dict(Order.STATUS_CHOICES):
        orders = orders.filter(status=status)
    else:
        status = ""
    if q:
        cond = (Q(customer_name__icontains=q) | Q(phone__icontains=q)
                | Q(user__username__icontains=q))
        if q.isdigit():
            cond |= Q(id=int(q))
        orders = orders.filter(cond)

    counts = {
        row["status"]: row["c"]
        for row in Order.objects.order_by().values("status").annotate(c=Count("id"))
    }
    status_tabs = [("", "Tất cả", sum(counts.values()))] + [
        (value, label, counts.get(value, 0)) for value, label in Order.STATUS_CHOICES
    ]

    paginator = Paginator(orders, 20)
    page_obj = paginator.get_page(request.GET.get("page", 1))
    extra = request.GET.copy()
    extra.pop("page", None)

    return render(request, "products/staff_orders.html", {
        "page_obj": page_obj,
        "status": status,
        "q": q,
        "status_tabs": status_tabs,
        "querystring": extra.urlencode(),
    })


@role_required("staff", "admin")
def staff_order_detail(request, order_id):
    order = get_object_or_404(
        Order.objects.select_related("user").prefetch_related("items__product"),
        id=order_id)
    labels = dict(Order.STATUS_CHOICES)
    next_statuses = [(s, labels[s]) for s in ORDER_TRANSITIONS.get(order.status, [])]
    return render(request, "products/staff_order_detail.html", {
        "order": order,
        "next_statuses": next_statuses,
    })


@require_POST
@role_required("staff", "admin")
def staff_order_update(request, order_id):
    new_status = request.POST.get("status", "")
    with transaction.atomic():
        order = get_object_or_404(Order.objects.select_for_update(), id=order_id)
        allowed = ORDER_TRANSITIONS.get(order.status, [])
        if new_status not in allowed:
            messages.error(request, "Không thể chuyển đơn sang trạng thái này.")
        elif (new_status in ("confirmed", "shipping") and order.payment_method == "bank"
              and order.payment_status != "paid"):
            messages.error(
                request, "Đơn chuyển khoản chưa nhận được tiền, hãy xác nhận thanh toán trước.")
        elif new_status == "cancelled":
            _cancel_order_and_restore(order, request.user)
            messages.success(request, f"Đã hủy đơn #{order.id} và hoàn lại tồn kho.")
        else:
            order.status = new_status
            fields = ["status", "updated_at"]
            if new_status == "completed" and order.payment_status == "unpaid":
                # COD: thu tiền khi giao xong
                order.payment_status = "paid"
                order.paid_at = timezone.now()
                fields += ["payment_status", "paid_at"]
            order.save(update_fields=fields)
            if new_status == "confirmed":
                transaction.on_commit(lambda: payments.send_order_email(order, "confirmed"))
            messages.success(
                request, f"Đơn #{order.id} đã chuyển sang: {order.get_status_display()}.")
    return redirect("products:staff_order_detail", order_id=order.id)


@require_POST
@role_required("staff", "admin")
def staff_payment_update(request, order_id):
    """Nhân viên xác nhận đã nhận tiền chuyển khoản, hoặc đã hoàn tiền cho khách."""
    action = request.POST.get("action", "")
    with transaction.atomic():
        order = get_object_or_404(Order.objects.select_for_update(), id=order_id)
        if (action == "paid" and order.payment_method == "bank"
                and order.payment_status == "unpaid" and order.status != "cancelled"):
            order.payment_status = "paid"
            order.paid_at = timezone.now()
            order.save(update_fields=["payment_status", "paid_at", "updated_at"])
            transaction.on_commit(lambda: payments.send_order_email(order, "paid"))
            messages.success(request, f"Đã xác nhận nhận tiền cho đơn #{order.id}.")
        elif action == "refunded" and order.payment_status == "refund_due":
            order.payment_status = "refunded"
            order.save(update_fields=["payment_status", "updated_at"])
            messages.success(request, f"Đã ghi nhận hoàn tiền cho đơn #{order.id}.")
        else:
            messages.error(request, "Không thể cập nhật thanh toán cho đơn này.")
    return redirect("products:staff_order_detail", order_id=order.id)


@role_required("admin")
def user_management(request):
    """Quản lý tài khoản: xem số liệu hành vi, đổi vai trò, khóa/mở khóa."""
    q = request.GET.get("q", "").strip()
    users = User.objects.select_related("profile").annotate(
        view_count=Count("interactions", filter=Q(interactions__action="view")),
        favorite_count=Count("interactions", filter=Q(interactions__action="favorite")),
        cart_count=Count("interactions", filter=Q(interactions__action="cart")),
        purchase_count=Count("interactions", filter=Q(interactions__action="purchase")),
        rating_count=Count("interactions", filter=Q(interactions__action="rating")),
        total_interactions=Count("interactions"),
    ).order_by("-total_interactions", "username")
    if q:
        users = users.filter(Q(username__icontains=q) | Q(email__icontains=q))

    paginator = Paginator(users, 20)
    page_obj = paginator.get_page(request.GET.get("page", 1))
    extra = request.GET.copy()
    extra.pop("page", None)

    return render(request, "products/user_management.html", {
        "page_obj": page_obj,
        "total_users": paginator.count,
        "role_choices": UserProfile.ROLE_CHOICES,
        "q": q,
        "querystring": extra.urlencode(),
    })


@require_POST
@role_required("admin")
def set_user_role(request, user_id):
    target = get_object_or_404(User, id=user_id)
    role = request.POST.get("role", "")
    if role not in dict(UserProfile.ROLE_CHOICES):
        messages.error(request, "Vai trò không hợp lệ.")
    elif target.id == request.user.id or target.is_superuser:
        messages.error(request, "Không thể đổi vai trò của tài khoản của bạn hoặc tài khoản siêu quản trị.")
    else:
        profile, _ = UserProfile.objects.get_or_create(user=target)
        profile.role = role
        profile.save(update_fields=["role", "updated_at"])
        messages.success(request, f"Đã đặt vai trò '{profile.get_role_display()}' cho {target.username}.")
    return redirect(request.META.get("HTTP_REFERER") or "products:user_management")


@require_POST
@role_required("admin")
def toggle_user_active(request, user_id):
    target = get_object_or_404(User, id=user_id)
    if target.id == request.user.id or target.is_superuser:
        messages.error(request, "Không thể khóa tài khoản của bạn hoặc tài khoản siêu quản trị.")
    else:
        target.is_active = not target.is_active
        target.save(update_fields=["is_active"])
        state = "mở khóa" if target.is_active else "khóa"
        messages.success(request, f"Đã {state} tài khoản {target.username}.")
    return redirect(request.META.get("HTTP_REFERER") or "products:user_management")


# ====================== NHẬP / XUẤT DỮ LIỆU (Bước 7) ======================

def _export_format(request):
    return "csv" if request.GET.get("format") == "csv" else "xlsx"


def _date_range(request):
    date_from = parse_date(request.GET.get("date_from"))
    date_to = parse_date(request.GET.get("date_to"))
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from
    return date_from, date_to


@role_required("staff", "admin")
def reports(request):
    return render(request, "products/reports.html", {
        "status_choices": Order.STATUS_CHOICES,
    })


@role_required("staff", "admin")
def export_orders(request):
    date_from, date_to = _date_range(request)
    sheets = orders_sheet(date_from, date_to, request.GET.get("status", ""))
    return build_response("don_hang", sheets, _export_format(request))


@role_required("staff", "admin")
def export_revenue(request):
    date_from, date_to = _date_range(request)
    return build_response("doanh_thu", revenue_sheets(date_from, date_to), _export_format(request))


@role_required("staff", "admin")
def export_stock(request):
    low_only = request.GET.get("low") == "1"
    return build_response("ton_kho", stock_sheet(low_only), _export_format(request))


@role_required("staff", "admin")
def export_products_file(request):
    return build_response("san_pham", products_sheet(), _export_format(request))


@role_required("admin")
def import_template(request):
    return build_response("mau_nhap_san_pham", template_sheets(), _export_format(request))


@role_required("admin")
def import_products(request):
    context = {"column_help": COLUMN_HELP, "file_error": None, "report": None}

    if request.method == "POST":
        uploaded = request.FILES.get("file")
        dry_run = request.POST.get("dry_run") == "on"

        if not uploaded:
            context["file_error"] = "Vui lòng chọn file để tải lên."
        else:
            try:
                rows = read_table(uploaded)
            except ImportFileError as exc:
                context["file_error"] = str(exc)
            else:
                category_map = {c.name.lower(): c for c in Category.objects.all()}
                valid, errors, seen = [], [], {}
                for row_no, record in rows:
                    data, errs = validate_row(record, seen, row_no, category_map)
                    if errs:
                        errors.append({
                            "row": row_no,
                            "name": data.get("name") or "(trống)",
                            "messages": errs,
                        })
                    else:
                        valid.append((row_no, data))

                created = updated = 0
                if valid and not dry_run:
                    created, updated = apply_import(valid, uploaded.name, request.user)

                context["report"] = {
                    "filename": uploaded.name,
                    "total": len(rows),
                    "valid": len(valid),
                    "error_count": len(errors),
                    "errors": errors,
                    "created": created,
                    "updated": updated,
                    "dry_run": dry_run,
                }

    return render(request, "products/import_products.html", context)


# ============================ IoT: QUẢN LÝ KHO (Bước 8) ============================

@role_required("staff", "admin")
def scan_page(request):
    return render(request, "products/scan.html")


def _scan_ok(product, delta):
    return JsonResponse({
        "status": "ok",
        "change": delta,
        "product": {
            "id": product.id, "name": product.name, "sku": product.sku,
            "stock": product.stock, "low": product.is_low_stock,
        },
    })


@require_POST
@role_required("staff", "admin")
def scan_submit(request):
    """Trang quét của nhân viên gọi (dùng phiên đăng nhập + CSRF)."""
    try:
        product, delta = process_scan(
            request.POST.get("sku"), request.POST.get("quantity", 1),
            request.POST.get("direction"), actor=request.user, source="trang quét web")
    except ScanError as exc:
        return JsonResponse(
            {"status": "error", "code": exc.code, "message": exc.message},
            status=exc.http_status)
    return _scan_ok(product, delta)


@csrf_exempt
@require_POST
def device_scan(request):
    """API cho thiết bị IoT (ESP32, script...): xác thực bằng token trong header."""
    expected = getattr(settings, "IOT_DEVICE_TOKEN", "")
    given = request.headers.get("X-Device-Token", "")
    if not expected or not hmac.compare_digest(given.encode(), expected.encode()):
        return JsonResponse(
            {"status": "error", "code": "unauthorized", "message": "Token thiết bị không hợp lệ."},
            status=401)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
        if not isinstance(payload, dict):
            raise ValueError
    except ValueError:
        payload = request.POST

    device = str(payload.get("device", "IoT"))[:30]
    try:
        product, delta = process_scan(
            payload.get("sku"), payload.get("quantity", 1), payload.get("direction"),
            actor=None, source=f"thiết bị {device}")
    except ScanError as exc:
        return JsonResponse(
            {"status": "error", "code": exc.code, "message": exc.message},
            status=exc.http_status)
    return _scan_ok(product, delta)


@role_required("staff", "admin")
def stock_dashboard(request):
    return render(request, "products/stock_dashboard.html")


@role_required("staff", "admin")
def stock_data(request):
    return JsonResponse(dashboard_data())


@role_required("staff", "admin")
def qr_sheet(request):
    q = request.GET.get("q", "").strip()
    products = Product.objects.exclude(sku__isnull=True).exclude(sku="")
    if q:
        products = products.filter(Q(name__icontains=q) | Q(sku__icontains=q))
    missing = Product.objects.filter(Q(sku__isnull=True) | Q(sku="")).count()

    items = list(products.order_by("sport", "name"))
    for p in items:
        p.qr_uri = segno.make_qr(p.sku, error="m").png_data_uri(scale=5, border=4)

    return render(request, "products/qr_sheet.html", {
        "products": items,
        "q": q,
        "missing": missing,
    })


@role_required("staff", "admin")
def product_qr(request, product_id):
    product = get_object_or_404(Product, id=product_id)
    if not product.sku:
        raise Http404
    buffer = io.BytesIO()
    segno.make_qr(product.sku, error="m").save(buffer, kind="png", scale=10, border=4)
    return HttpResponse(buffer.getvalue(), content_type="image/png")



@role_required("staff", "admin")
def insights_page(request):
    """Trang 'Gợi ý nhập hàng' bằng tiếng Việt đơn giản cho chủ shop / nhân viên."""
    return render(request, "products/insights.html")


@role_required("staff", "admin")
def insights_data(request):
    """Trang tự gọi lại mỗi 60 giây để cập nhật, không cần bấm F5."""
    return JsonResponse(restock_payload())


@role_required("staff", "admin")
def insights_export(request):
    """Tải danh sách cần nhập hàng về Excel (CSV có dấu tiếng Việt)."""
    data = restock_payload(limit=1000)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="de_xuat_nhap_hang.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(["Mã SKU", "Tên sản phẩm", "Môn", "Tồn hiện tại",
                     "Mức độ", "Nên nhập thêm", "Lý do"])
    for it in data["items"]:
        if it["status"] in ("urgent", "soon"):
            writer.writerow([it["sku"], it["name"], it["sport"], it["stock"],
                             it["label"], it["suggest_qty"], it["message"]])
    return response


# ---------- Chatbot tư vấn cho khách ----------

@require_POST
def chat_api(request):
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
        if not isinstance(payload, dict):
            raise ValueError
    except ValueError:
        return JsonResponse({"text": "Yêu cầu không hợp lệ."}, status=400)

    try:
        product_id = int(payload.get("product_id") or 0) or None
    except (TypeError, ValueError):
        product_id = None

    user = get_session_user(request)
    result = chatbot.reply(
        str(payload.get("message", ""))[:300], user=user, product_id=product_id,
        memory=request.session.get("chat_ctx", {}))
    request.session["chat_ctx"] = result.pop("memory")
    return JsonResponse(result)

from .info_pages import INFO_PAGES


def info_page(request, slug):
    page = INFO_PAGES.get(slug)
    if page is None:
        raise Http404
    return render(request, "products/info_page.html", {"page": page})


@login_required_session
def my_favorites(request):
    user = get_session_user(request)
    favs = (UserInteraction.objects
            .filter(user=user, action="favorite")
            .select_related("product")
            .order_by("-created_at"))
    products = [f.product for f in favs]
    return render(request, "products/my_favorites.html", {"products": products})


@login_required_session
def my_account(request):
    user = get_session_user(request)
    profile, _ = UserProfile.objects.get_or_create(user=user)

    # Người dùng demo (chọn từ dropdown) không có mật khẩu thật nên ẩn phần đổi mật khẩu
    can_change_password = request.user.is_authenticated
    pw_form = PasswordChangeForm(request.user) if can_change_password else None
    form = {"full_name": profile.full_name, "phone": profile.phone, "address": profile.address}
    errors = []

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "profile":
            form = {
                "full_name": request.POST.get("full_name", "").strip(),
                "phone": request.POST.get("phone", "").replace(" ", ""),
                "address": request.POST.get("address", "").strip(),
            }
            if form["phone"] and not re.fullmatch(r"(0\d{9,10}|\+84\d{9})", form["phone"]):
                errors.append("Số điện thoại không hợp lệ (ví dụ 0912345678).")
            if not errors:
                profile.full_name = form["full_name"]
                profile.phone = form["phone"]
                profile.address = form["address"]
                profile.save(update_fields=["full_name", "phone", "address", "updated_at"])
                messages.success(request, "Đã cập nhật thông tin tài khoản.")
                return redirect("products:my_account")

        elif action == "password" and can_change_password:
            pw_form = PasswordChangeForm(request.user, request.POST)
            if pw_form.is_valid():
                updated_user = pw_form.save()
                update_session_auth_hash(request, updated_user)  # giữ đăng nhập sau khi đổi
                messages.success(request, "Đã đổi mật khẩu.")
                return redirect("products:my_account")

    if pw_form:
        for f in pw_form.fields.values():
            f.widget.attrs["class"] = "field"

    return render(request, "products/my_account.html", {
        "account_user": user,
        "form": form,
        "errors": errors,
        "pw_form": pw_form,
    })