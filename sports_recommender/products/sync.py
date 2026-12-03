"""Đồng bộ dữ liệu giữa CSDL cục bộ (SQLite) và CSDL trực tuyến (SQL Server 2025 hoặc PostgreSQL).

Quy tắc đồng bộ:
- Hai CSDL tự sinh id riêng nên mỗi bản ghi được nhận diện bằng KHÓA TỰ NHIÊN
  (tên đăng nhập, mã SKU, tên danh mục, người dùng + thời điểm tạo đơn...), không dùng id.
- Bản ghi có updated_at (Product, Order, UserProfile): bản ghi CẬP NHẬT GẦN NHẤT THẮNG;
  bằng nhau thì giữ nguyên.
- Bản ghi chỉ thêm mới, không bao giờ ghi đè: User, Category, StockMovement,
  UserInteraction, OrderDetail.
- UserInteraction: một người có thể thêm giỏ / mua CÙNG một sản phẩm nhiều lần nên mỗi dòng được
  nhận diện bằng (người dùng, sản phẩm, hành vi, thời điểm làm tròn giây) và được ĐẾM: bên đích
  thiếu bao nhiêu dòng thì thêm bấy nhiêu (bản cũ chỉ giữ 1 dòng cho mỗi bộ ba nên luôn thiếu dòng).
- Tồn kho (Product.stock) KHÔNG ghi đè theo thời gian. Nó được cộng dồn từ các dòng
  StockMovement mới của bên kia, nên không mất chênh lệch khi hai bên cùng bán hàng.
- Giỏ hàng (CartItem) là dữ liệu tạm nên không đồng bộ.
"""

from collections import Counter, OrderedDict, defaultdict
from contextlib import contextmanager

from django.contrib.auth.models import User
from django.db import transaction

from .models import (
    Category, Order, OrderDetail, Product, StockMovement, UserInteraction, UserProfile,
)

# Các trường thời gian tự động: phải giữ NGUYÊN giá trị của bản ghi gốc khi sao chép
TIMESTAMP_FIELDS = {
    Category: ("updated_at",),
    Product: ("created_at", "updated_at"),
    Order: ("created_at", "updated_at"),
    StockMovement: ("created_at",),
    UserInteraction: ("created_at",),
    UserProfile: ("updated_at",),
}


@contextmanager
def preserve_timestamps():
    """Tạm tắt auto_now / auto_now_add để ghi đúng thời điểm của bản ghi gốc."""
    saved = []
    for model, names in TIMESTAMP_FIELDS.items():
        for name in names:
            field = model._meta.get_field(name)
            saved.append((field, field.auto_now, field.auto_now_add))
            field.auto_now = False
            field.auto_now_add = False
    try:
        yield
    finally:
        for field, auto_now, auto_now_add in saved:
            field.auto_now = auto_now
            field.auto_now_add = auto_now_add


def _stats():
    return {"created": 0, "updated": 0, "unchanged": 0, "kept_newer": 0}


def _pkey(sku, name, brand):
    """Khóa tự nhiên của sản phẩm: mã SKU, nếu không có thì tên + thương hiệu."""
    sku = (sku or "").strip().lower()
    if sku:
        return ("sku", sku)
    return ("nb", (name or "").strip().lower(), (brand or "").strip().lower())


def _sync_categories(src, dst):
    existing = {c.name.lower(): c.id for c in Category.objects.using(dst)}
    stats = _stats()
    for c in Category.objects.using(src):
        if c.name.lower() in existing:
            stats["unchanged"] += 1
            continue
        obj = Category.objects.using(dst).create(name=c.name, updated_at=c.updated_at)
        existing[c.name.lower()] = obj.id
        stats["created"] += 1
    return existing, stats


def _sync_users(src, dst):
    """Chỉ thêm tài khoản chưa có (không ghi đè mật khẩu hay quyền)."""
    existing = {u.username.lower() for u in User.objects.using(dst).only("username")}
    new_users = []
    stats = _stats()
    for u in User.objects.using(src):
        if u.username.lower() in existing:
            stats["unchanged"] += 1
            continue
        new_users.append(User(
            username=u.username, password=u.password, email=u.email,
            first_name=u.first_name, last_name=u.last_name,
            is_staff=u.is_staff, is_superuser=u.is_superuser, is_active=u.is_active,
            date_joined=u.date_joined, last_login=u.last_login,
        ))
        stats["created"] += 1
    if new_users:
        # bulk_create không kích hoạt tín hiệu tự tạo hồ sơ; hồ sơ được đồng bộ ở bước sau
        User.objects.using(dst).bulk_create(new_users, batch_size=200)
    user_ids = {u.username: u.id for u in User.objects.using(dst).only("username")}
    return user_ids, stats


def _sync_profiles(src, dst, user_ids):
    dst_profiles = {p.user_id: p for p in UserProfile.objects.using(dst)}
    stats = _stats()
    for p in UserProfile.objects.using(src).select_related("user"):
        dst_uid = user_ids.get(p.user.username)
        if dst_uid is None:
            continue
        fields = dict(role=p.role, full_name=p.full_name, phone=p.phone, address=p.address)
        d = dst_profiles.get(dst_uid)
        if d is None:
            UserProfile.objects.using(dst).create(user_id=dst_uid, updated_at=p.updated_at, **fields)
            stats["created"] += 1
        elif p.updated_at > d.updated_at:
            UserProfile.objects.using(dst).filter(pk=d.pk).update(updated_at=p.updated_at, **fields)
            stats["updated"] += 1
        elif p.updated_at < d.updated_at:
            stats["kept_newer"] += 1
        else:
            stats["unchanged"] += 1
    return stats


def _sync_products(src, dst, category_ids):
    """Trường thông tin theo 'cập nhật gần nhất thắng'; tồn kho chỉ sao chép khi tạo mới."""
    dst_products = {_pkey(p.sku, p.name, p.brand): p for p in Product.objects.using(dst)}
    src_category_names = {c.id: c.name.lower() for c in Category.objects.using(src)}
    stats = _stats()
    product_map = {}      # id bên nguồn -> id bên đích
    created_ids = set()   # id (bên đích) các sản phẩm vừa tạo trong lần đồng bộ này

    for p in Product.objects.using(src).order_by("id"):
        key = _pkey(p.sku, p.name, p.brand)
        category_id = category_ids.get(src_category_names.get(p.category_id)) if p.category_id else None
        fields = dict(
            name=p.name, sport=p.sport, brand=p.brand, price=p.price,
            description=p.description, image_url=p.image_url, sku=p.sku,
            available_sizes=p.available_sizes, low_stock_threshold=p.low_stock_threshold,
            category_id=category_id,
        )
        d = dst_products.get(key)
        p_info = p.info_updated_at or p.updated_at
        if d is None:
            obj = Product.objects.using(dst).create(
                stock=p.stock, created_at=p.created_at, updated_at=p.updated_at, **fields)
            Product.objects.using(dst).filter(pk=obj.pk).update(info_updated_at=p_info)
            dst_products[key] = obj
            created_ids.add(obj.id)
            product_map[p.id] = obj.id
            stats["created"] += 1
            continue
        product_map[p.id] = d.id
        d_info = d.info_updated_at or d.updated_at
        if p_info > d_info:
            Product.objects.using(dst).filter(pk=d.pk).update(
                updated_at=p.updated_at, info_updated_at=p_info, **fields)
            stats["updated"] += 1
        elif p_info < d_info:
            stats["kept_newer"] += 1
        else:
            stats["unchanged"] += 1
    return dst_products, product_map, created_ids, stats


def _sync_movements(src, dst, dst_products, product_map, user_ids, created_ids, warnings):
    """Nhật ký kho chỉ thêm mới; tồn kho được cộng dồn theo các dòng mới."""
    dst_key_by_id = {obj.id: key for key, obj in dst_products.items()}

    def mkey(pkey, created_at, reason, change, username):
        return (pkey, created_at, reason, change, username or "")

    existing = set()
    for m in StockMovement.objects.using(dst).select_related("created_by"):
        existing.add(mkey(dst_key_by_id.get(m.product_id), m.created_at, m.reason, m.change,
                          m.created_by.username if m.created_by else ""))

    stats = _stats()
    new_rows = []
    delta = defaultdict(int)
    for m in StockMovement.objects.using(src).select_related("product", "created_by"):
        username = m.created_by.username if m.created_by else ""
        key = mkey(_pkey(m.product.sku, m.product.name, m.product.brand),
                   m.created_at, m.reason, m.change, username)
        if key in existing:
            stats["unchanged"] += 1
            continue
        existing.add(key)
        dst_pid = product_map[m.product_id]
        new_rows.append(StockMovement(
            product_id=dst_pid, change=m.change, reason=m.reason, note=m.note,
            created_by_id=user_ids.get(username) if username else None,
            created_at=m.created_at))
        if dst_pid not in created_ids:   # sản phẩm mới tạo đã mang sẵn tồn kho cuối
            delta[dst_pid] += m.change
        stats["created"] += 1
    if new_rows:
        StockMovement.objects.using(dst).bulk_create(new_rows, batch_size=500)

    for pid, change in delta.items():
        product = Product.objects.using(dst).get(pk=pid)
        new_stock = product.stock + change
        if new_stock < 0:
            warnings.append(
                f"Tồn kho '{product.name}' âm sau khi gộp ({new_stock}): hai bên cùng bán quá số lượng. "
                f"Đã đặt về 0, cần kiểm tra thủ công.")
            new_stock = 0
        Product.objects.using(dst).filter(pk=pid).update(stock=new_stock)
    return stats


def _sync_orders(src, dst, user_ids, product_map, warnings):
    dst_orders = {(o.user.username, o.created_at): o
                  for o in Order.objects.using(dst).select_related("user")}
    stats = _stats()
    for o in Order.objects.using(src).select_related("user").prefetch_related("items"):
        key = (o.user.username, o.created_at)
        fields = dict(
            customer_name=o.customer_name, phone=o.phone, shipping_address=o.shipping_address,
            total_amount=o.total_amount, status=o.status, payment_method=o.payment_method,
            payment_status=o.payment_status, paid_at=o.paid_at)
        
        d = dst_orders.get(key)
        if d is None:
            uid = user_ids.get(o.user.username)
            if uid is None:
                warnings.append(f"Bỏ qua đơn #{o.id}: không tìm thấy tài khoản '{o.user.username}' ở nơi nhận.")
                continue
            obj = Order.objects.using(dst).create(
                user_id=uid, created_at=o.created_at, updated_at=o.updated_at, **fields)
            OrderDetail.objects.using(dst).bulk_create([
                OrderDetail(order_id=obj.id, product_id=product_map[i.product_id],
                            quantity=i.quantity, size=i.size, price=i.price)
                for i in o.items.all()
            ])
            stats["created"] += 1
        elif o.updated_at > d.updated_at:
            Order.objects.using(dst).filter(pk=d.pk).update(updated_at=o.updated_at, **fields)
            stats["updated"] += 1
        elif o.updated_at < d.updated_at:
            stats["kept_newer"] += 1
        else:
            stats["unchanged"] += 1
    return stats


def _sec(dt):
    """Làm tròn xuống giây: chịu được chênh lệch độ chính xác thời gian giữa các CSDL."""
    return dt.replace(microsecond=0)


def _sync_interactions(src, dst, dst_products, product_map):
    """Hành vi người dùng (dữ liệu huấn luyện mô hình gợi ý): chỉ thêm mới, có đếm số lượng."""
    dst_key_by_id = {obj.id: key for key, obj in dst_products.items()}
    src_key_by_id = {p.id: _pkey(p.sku, p.name, p.brand) for p in Product.objects.using(src)}

    have = Counter()    # số dòng đã có ở đích theo từng khóa
    for username, pid, action, created_at in UserInteraction.objects.using(dst).values_list(
            "user__username", "product_id", "action", "created_at"):
        have[(username, dst_key_by_id.get(pid), action, _sec(created_at))] += 1
    dst_user_ids = {u.username: u.id for u in User.objects.using(dst).only("username")}

    stats = _stats()
    new_rows = []
    seen = Counter()    # số dòng cùng khóa đã gặp ở nguồn
    rows = UserInteraction.objects.using(src).values_list(
        "user__username", "product_id", "action", "rating_value", "created_at")
    for username, pid, action, rating, created_at in rows:
        key = (username, src_key_by_id.get(pid), action, _sec(created_at))
        seen[key] += 1
        if seen[key] <= have.get(key, 0):        # đích đã có đủ số dòng này
            stats["unchanged"] += 1
            continue
        uid = dst_user_ids.get(username)
        if uid is None or pid not in product_map:
            continue
        new_rows.append(UserInteraction(
            user_id=uid, product_id=product_map[pid], action=action,
            rating_value=rating, created_at=created_at))
        stats["created"] += 1
    if new_rows:
        UserInteraction.objects.using(dst).bulk_create(new_rows, batch_size=500)
    return stats


def sync_one_way(src, dst, dry_run=False):
    """Đồng bộ MỘT chiều src -> dst trong một giao dịch. Trả về (thống kê, cảnh báo)."""
    report = OrderedDict()
    warnings = []
    with preserve_timestamps():
        with transaction.atomic(using=dst):
            category_ids, report["Danh mục"] = _sync_categories(src, dst)
            user_ids, report["Tài khoản"] = _sync_users(src, dst)
            report["Hồ sơ người dùng"] = _sync_profiles(src, dst, user_ids)
            dst_products, product_map, created_ids, report["Sản phẩm"] = _sync_products(
                src, dst, category_ids)
            report["Nhật ký kho (và tồn kho)"] = _sync_movements(
                src, dst, dst_products, product_map, user_ids, created_ids, warnings)
            report["Đơn hàng"] = _sync_orders(src, dst, user_ids, product_map, warnings)
            report["Hành vi người dùng"] = _sync_interactions(src, dst, dst_products, product_map)
            if dry_run:
                transaction.set_rollback(True, using=dst)
    return report, warnings