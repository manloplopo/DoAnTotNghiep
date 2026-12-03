"""Thanh toán chuyển khoản (VietQR) và email xác nhận đơn hàng.

Không gọi cổng thanh toán nào: khách quét mã QR, nhân viên đối chiếu sao kê rồi bấm
"Xác nhận đã nhận tiền" ở trang xử lý đơn. Cấu hình ở settings.py (xem SETTINGS_ADDITIONS.txt).
"""

from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.core.mail import send_mail
from django.urls import reverse


def hold_hours():
    return int(getattr(settings, "BANK_HOLD_HOURS", 24))


def payment_deadline(order):
    return order.created_at + timedelta(hours=hold_hours())


def transfer_info(order):
    """Thông tin chuyển khoản + ảnh QR (dịch vụ tạo QR công khai qr.sepay.vn)."""
    bank = getattr(settings, "SHOP_BANK", {})
    params = {
        "acc": bank.get("account_no", ""),
        "bank": bank.get("bank", ""),
        "amount": int(order.total_amount),
        "des": order.payment_code,
        "template": "compact",
    }
    return {
        "qr_url": "https://qr.sepay.vn/img?" + urlencode(params),
        "bank": bank.get("bank", ""),
        "account_no": bank.get("account_no", ""),
        "account_name": bank.get("account_name", ""),
        "code": order.payment_code,
        "deadline": payment_deadline(order),
    }


def _money(value):
    return f"{int(value):,}".replace(",", ".") + " đ"


def _order_lines(order):
    lines = []
    for item in order.items.select_related("product"):
        size = f" ({item.size})" if item.size else ""
        lines.append(f"- {item.product.name}{size} x{item.quantity}: {_money(item.price * item.quantity)}")
    return "\n".join(lines)


def send_order_email(order, kind):
    """kind: 'placed' (đã đặt) | 'confirmed' (cửa hàng xác nhận) | 'paid' (đã nhận tiền).
    Lỗi gửi mail không làm hỏng đơn hàng."""
    email = (order.user.email or "").strip()
    if not email:
        return
    shop = getattr(settings, "SHOP_NAME", "Cửa hàng")

    subjects = {
        "placed": f"[{shop}] Đã nhận đơn hàng #{order.id}",
        "confirmed": f"[{shop}] Đơn hàng #{order.id} đã được xác nhận",
        "paid": f"[{shop}] Đã nhận thanh toán đơn hàng #{order.id}",
    }
    intro = {
        "placed": "Cảm ơn bạn đã đặt hàng. Cửa hàng đã nhận được đơn của bạn.",
        "confirmed": "Cửa hàng đã xác nhận đơn hàng của bạn và sẽ sớm giao hàng.",
        "paid": "Cửa hàng đã nhận được tiền chuyển khoản của bạn.",
    }
    if kind not in subjects:
        return

    body = [f"Chào {order.customer_name},", "", intro[kind], "",
            f"Mã đơn: #{order.id}", f"Sản phẩm:", _order_lines(order),
            f"Tổng tiền: {_money(order.total_amount)}",
            f"Giao tới: {order.shipping_address} ({order.phone})",
            f"Thanh toán: {order.get_payment_method_display()} - {order.get_payment_status_display()}"]
    if kind == "placed" and order.payment_method == "bank":
        info = transfer_info(order)
        body += ["", "Vui lòng chuyển khoản:",
                 f"  Ngân hàng: {info['bank']}", f"  Số tài khoản: {info['account_no']}",
                 f"  Chủ tài khoản: {info['account_name']}",
                 f"  Số tiền: {_money(order.total_amount)}", f"  Nội dung: {info['code']}",
                 f"Đơn được giữ {hold_hours()} giờ, quá hạn chưa thanh toán sẽ tự hủy."]
    body += ["", f"Xem đơn hàng: {reverse('products:order_detail', args=[order.id])}"]

    try:
        send_mail(subjects[kind], "\n".join(body), None, [email], fail_silently=True)
    except Exception:
        pass
