"""Xử lý quét mã QR/mã vạch từ thiết bị IoT (module GM65) cho quản lý kho."""

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import Product, StockMovement

MAX_QTY = 1000


class ScanError(Exception):
    def __init__(self, message, code="invalid", http_status=400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.http_status = http_status


def process_scan(raw_sku, quantity, direction, actor=None, source="web"):
    """Nhập (direction='in') hoặc xuất (direction='out') kho theo mã SKU.
    Trả về (product, delta). Ném ScanError khi dữ liệu sai hoặc không đủ hàng."""
    sku = (raw_sku or "").strip()
    if not sku:
        raise ScanError("Mã quét trống.")
    if len(sku) > 50:
        raise ScanError("Mã quét quá dài.")
    if direction not in ("in", "out"):
        raise ScanError("Chiều quét phải là 'in' (nhập) hoặc 'out' (xuất).")
    try:
        quantity = int(quantity)
    except (TypeError, ValueError):
        raise ScanError("Số lượng không hợp lệ.")
    if not 1 <= quantity <= MAX_QTY:
        raise ScanError(f"Số lượng phải từ 1 đến {MAX_QTY}.")

    delta = quantity if direction == "in" else -quantity
    window = getattr(settings, "IOT_SCAN_DEDUP_SECONDS", 2)

    with transaction.atomic():
        product = Product.objects.select_for_update().filter(sku__iexact=sku).first()
        if product is None:
            raise ScanError(f"Không tìm thấy sản phẩm có mã {sku}.", "not_found", 404)

        # Module quét liên tục có thể gửi cùng một mã nhiều lần: chặn quét lặp
        since = timezone.now() - timedelta(seconds=window)
        if StockMovement.objects.filter(
            product=product, reason="iot_scan", change=delta, created_at__gte=since
        ).exists():
            raise ScanError("Bỏ qua lần quét trùng (quét lặp trong vài giây).", "duplicate", 409)

        if direction == "out" and product.stock < quantity:
            raise ScanError(
                f"Tồn kho không đủ: '{product.name}' chỉ còn {product.stock}.",
                "insufficient", 409)

        product.stock += delta
        product.save(update_fields=["stock", "updated_at"])
        StockMovement.objects.create(
            product=product, change=delta, reason="iot_scan",
            note=f"{'Nhập' if direction == 'in' else 'Xuất'} kho qua {source}, mã {sku}"[:255],
            created_by=actor,
        )
    return product, delta


def dashboard_data(limit_movements=15, limit_products=300):
    """Dữ liệu cho dashboard tồn kho (dạng JSON)."""
    total = out_count = low_count = 0
    products = []
    for p in Product.objects.order_by("stock", "name"):
        total += 1
        if p.stock <= 0:
            state = "out"
            out_count += 1
        elif p.is_low_stock:
            state = "low"
            low_count += 1
        else:
            state = "ok"
        if len(products) < limit_products:
            products.append({
                "id": p.id, "sku": p.sku or "", "name": p.name,
                "sport": p.get_sport_display(), "stock": p.stock,
                "threshold": p.low_stock_threshold, "state": state,
            })

    movements = []
    recent = StockMovement.objects.select_related("product", "created_by").order_by("-created_at")
    for m in recent[:limit_movements]:
        movements.append({
            "time": timezone.localtime(m.created_at).strftime("%H:%M:%S %d/%m"),
            "product": m.product.name,
            "sku": m.product.sku or "",
            "change": m.change,
            "reason": m.get_reason_display(),
            "by": m.created_by.username if m.created_by else "Thiết bị IoT",
        })

    return {
        "summary": {"total": total, "low": low_count, "out": out_count},
        "products": products,
        "movements": movements,
    }