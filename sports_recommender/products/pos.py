"""Bán hàng tại quầy: chọn món, thu tiền, tạo đơn hoàn thành, trừ kho, in hóa đơn.
Không đổi model nên không cần migrate."""
import json
from urllib.parse import quote, urlencode

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .decorators import role_required
from .models import Order, OrderDetail, Product, StockMovement

COUNTER_ADDRESS = "Mua tại cửa hàng"   # dấu hiệu phân biệt đơn tại quầy


class PosError(Exception):
    pass


def _parse_items(raw):
    """[{sku, size, qty}] -> {(sku, size): qty}; gộp dòng trùng."""
    try:
        lines = {}
        for row in json.loads(raw or "[]"):
            sku, size, qty = str(row["sku"]), str(row.get("size", "")), int(row["qty"])
            if qty <= 0:
                raise ValueError
            lines[(sku, size)] = lines.get((sku, size), 0) + qty
    except (ValueError, KeyError, TypeError, AttributeError):
        raise PosError("Danh sách món không hợp lệ.")
    if not lines:
        raise PosError("Chưa có món nào.")
    return lines


def _create_counter_order(staff, lines, method, name, phone):
    """Tất cả trong một giao dịch: lỗi ở bước nào thì hoàn tác hết."""
    with transaction.atomic():
        skus = {sku for sku, _ in lines}
        # Khóa theo thứ tự id, giống đặt hàng online, để tránh deadlock
        locked = {p.sku: p for p in
                  Product.objects.select_for_update().filter(sku__in=skus).order_by("id")}
        need = {}
        for (sku, size), qty in lines.items():
            p = locked.get(sku)
            if p is None:
                raise PosError(f"Không tìm thấy mã {sku}.")
            if p.size_list() and size not in p.size_list():
                raise PosError(f"Chọn size cho “{p.name}”.")
            need[sku] = need.get(sku, 0) + qty
        for sku, qty in need.items():
            if locked[sku].stock < qty:
                raise PosError(f"“{locked[sku].name}” chỉ còn {locked[sku].stock}.")

        order = Order.objects.create(
            user=staff,                      # nhân viên lập đơn
            customer_name=name or "Khách lẻ", phone=phone,
            shipping_address=COUNTER_ADDRESS,
            total_amount=sum(locked[s].price * q for (s, _), q in lines.items()),
            status="completed",
            payment_method="bank" if method == "bank" else "cod",   # cod = thu tiền mặt
            payment_status="paid", paid_at=timezone.now(),
        )
        for (sku, size), qty in lines.items():
            p = locked[sku]
            OrderDetail.objects.create(order=order, product=p, quantity=qty,
                                       size=size if p.size_list() else "", price=p.price)
        for sku, qty in need.items():
            p = locked[sku]
            p.stock -= qty
            p.save(update_fields=["stock", "updated_at"])
            StockMovement.objects.create(product=p, change=-qty, reason="sale",
                                         note=f"Bán tại quầy #{order.id}", created_by=staff)
    # Không ghi UserInteraction: tránh tính sở thích của khách vãng lai cho nhân viên
    return order


@role_required("staff", "admin")
def pos_page(request):
    items_json = "[]"
    if request.method == "POST":
        items_json = request.POST.get("items", "[]")
        method = request.POST.get("method", "cash")
        try:
            if method == "bank" and request.POST.get("received") != "on":
                raise PosError("Hãy kiểm tra đã nhận tiền rồi đánh dấu xác nhận.")
            order = _create_counter_order(
                request.user, _parse_items(items_json), method,
                request.POST.get("name", "").strip()[:150],
                request.POST.get("phone", "").strip()[:20])
        except PosError as exc:
            messages.error(request, str(exc))
        else:
            return redirect("products:pos_receipt", order_id=order.id)

    catalog = [{"sku": p.sku, "name": p.name, "price": int(p.price),
                "stock": p.stock, "sizes": p.size_list()}
               for p in Product.objects.exclude(sku__isnull=True).exclude(sku="").order_by("name")]
    bank = settings.SHOP_BANK
    qr_base = "https://img.vietqr.io/image/{}-{}-compact2.png?{}".format(
        quote(bank["bank"]), quote(bank["account_no"]),
        urlencode({"accountName": bank["account_name"], "addInfo": "MUA TAI QUAY"}))
    return render(request, "products/pos.html",
                  {"catalog": catalog, "items_json": items_json, "qr_base": qr_base})


@role_required("staff", "admin")
def pos_receipt(request, order_id):
    order = get_object_or_404(Order.objects.prefetch_related("items__product"),
                              id=order_id, shipping_address=COUNTER_ADDRESS)
    return render(request, "products/pos_receipt.html",
                  {"order": order, "shop_name": settings.SHOP_NAME})
