from django.contrib.auth.models import User
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

class Category(models.Model):
    """Danh mục sản phẩm (giày, quần áo, dụng cụ, phụ kiện)."""

    name = models.CharField("Tên danh mục", max_length=100, unique=True)
    updated_at = models.DateTimeField("Cập nhật lần cuối", auto_now=True)

    class Meta:
        verbose_name = "Danh mục"
        verbose_name_plural = "Danh mục"
        ordering = ["name"]

    def __str__(self):
        return self.name




class Product(models.Model):
    """Sản phẩm thể thao (giày, quần áo, dụng cụ tập luyện...)."""

    SPORT_CHOICES = [
        ("cau_long", "Cầu lông"),
        ("tennis", "Tennis"),
        ("bong_da", "Bóng đá"),
        ("chay_bo", "Chạy bộ"),
        ("gym", "Gym / Tập luyện"),
        ("khac", "Khác"),
    ]

    name = models.CharField("Tên sản phẩm", max_length=255)
    sport = models.CharField("Môn thể thao", max_length=50, choices=SPORT_CHOICES)
    brand = models.CharField("Thương hiệu", max_length=100, blank=True)
    price = models.DecimalField("Giá (VNĐ)", max_digits=12, decimal_places=0)
    description = models.TextField("Mô tả", blank=True)
    image_url = models.URLField("Ảnh sản phẩm", blank=True)
    created_at = models.DateTimeField("Ngày tạo", auto_now_add=True)

    category = models.ForeignKey(
        Category, verbose_name="Danh mục", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="products",
    )

    # MỚI: kho hàng, mã quét QR/barcode, size, thời điểm cập nhật
    sku = models.CharField(
        "Mã SKU / QR / Barcode", max_length=50, unique=True, null=True, blank=True
    )
    stock = models.PositiveIntegerField("Tồn kho", default=0)
    low_stock_threshold = models.PositiveIntegerField("Ngưỡng cảnh báo tồn thấp", default=5)
    available_sizes = models.CharField(
        "Các size có sẵn", max_length=200, blank=True,
        help_text="Cách nhau bằng dấu phẩy, ví dụ: S,M,L hoặc 39,40,41",
    )
    updated_at = models.DateTimeField("Cập nhật lần cuối", auto_now=True)

    info_updated_at = models.DateTimeField(
        "Sửa thông tin lần cuối", null=True, blank=True, editable=False,
        help_text="Chỉ đổi khi sửa thông tin (giá, tên, mô tả...), không đổi khi chỉ thay đổi tồn kho",
    )

    class Meta:
        verbose_name = "Sản phẩm"
        verbose_name_plural = "Sản phẩm"
        ordering = ["-created_at"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        fields = kwargs.get("update_fields")
        # Bán hàng / nhập kho / quét IoT chỉ lưu stock + updated_at -> không tính là "sửa thông tin"
        if fields is None or set(fields) - {"stock", "updated_at"}:
            self.info_updated_at = timezone.now()
            if fields is not None:
                kwargs["update_fields"] = list(fields) + ["info_updated_at"]
        super().save(*args, **kwargs)



    @property
    def is_low_stock(self):
        return self.stock <= self.low_stock_threshold

   



    def size_list(self):
        return [s.strip() for s in self.available_sizes.split(",") if s.strip()]


class UserInteraction(models.Model):
    """Ghi lại hành vi của người dùng với sản phẩm — dữ liệu đầu vào cho
    mô hình gợi ý (Collaborative Filtering / Content-based Filtering)."""

    ACTION_CHOICES = [
        ("view", "Xem sản phẩm"),
        ("favorite", "Yêu thích"),
        ("cart", "Thêm vào giỏ hàng"),
        ("purchase", "Mua sản phẩm"),
        ("rating", "Đánh giá"),
    ]

    # Bảng trọng số quy đổi hành vi ngầm định (Implicit Feedback) thành điểm số ma trận CF
    IMPLICIT_WEIGHTS = {
        "view": 1.0,
        "favorite": 2.5,
        "cart": 3.5,
        "purchase": 5.0,
    }

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="interactions")
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="interactions")
    action = models.CharField("Loại hành vi", max_length=20, choices=ACTION_CHOICES)
    rating_value = models.PositiveSmallIntegerField(
        "Điểm đánh giá (1-5)",
        null=True,
        blank=True,
        help_text="Chỉ điền khi action = rating",
    )
    created_at = models.DateTimeField("Thời điểm", auto_now_add=True)

    class Meta:
        verbose_name = "Tương tác người dùng"
        verbose_name_plural = "Tương tác người dùng"
        indexes = [
            models.Index(fields=["user", "product"]),
            models.Index(fields=["action"]),
            models.Index(fields=["-created_at"]),
        ]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user} - {self.action} - {self.product}"

    def get_weight(self):
        """
        Trả về giá trị tương tác phục vụ tính toán ma trận tương tác (CF):
        - Nếu là đánh giá rõ ràng (rating): lấy chính điểm đánh giá (1.0 đến 5.0).
        - Nếu là hành vi ngầm định: lấy theo bảng trọng số.
        """
        if self.action == "rating" and self.rating_value is not None:
            return float(self.rating_value)
        return self.IMPLICIT_WEIGHTS.get(self.action, 1.0)


class Order(models.Model):
    STATUS_CHOICES = (
        ("pending", "Chờ xử lý"),
        ("confirmed", "Đã xác nhận"),
        ("shipping", "Đang giao hàng"),
        ("completed", "Hoàn thành"),
        ("cancelled", "Đã hủy"),
    )
    # MỚI
    PAYMENT_CHOICES = (
        ("cod", "Thanh toán khi nhận hàng (COD)"),
        ("bank", "Chuyển khoản ngân hàng"),
    )
    PAYMENT_STATUS_CHOICES = (
        ("unpaid", "Chưa thanh toán"),
        ("paid", "Đã thanh toán"),
        ("refund_due", "Cần hoàn tiền"),
        ("refunded", "Đã hoàn tiền"),
    )

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="orders")
    customer_name = models.CharField(max_length=150, verbose_name="Họ tên người nhận")
    phone = models.CharField(max_length=20, verbose_name="Số điện thoại")
    shipping_address = models.TextField(verbose_name="Địa chỉ nhận hàng")
    total_amount = models.DecimalField(max_digits=12, decimal_places=0, default=0, verbose_name="Tổng tiền")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending", verbose_name="Trạng thái")
    payment_method = models.CharField(                       # MỚI
        max_length=20, choices=PAYMENT_CHOICES, default="cod", verbose_name="Phương thức thanh toán"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Ngày đặt")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Cập nhật lần cuối")  # MỚI

    payment_status = models.CharField(
        max_length=20, choices=PAYMENT_STATUS_CHOICES, default="unpaid",
        verbose_name="Trạng thái thanh toán",
    )
    paid_at = models.DateTimeField(null=True, blank=True, verbose_name="Thanh toán lúc")

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Đơn hàng"
        verbose_name_plural = "Quản lý đơn hàng"

    def __str__(self):
        return f"Đơn hàng #{self.id} - {self.customer_name}"
    @property
    def payment_code(self):
        """Nội dung chuyển khoản khách phải ghi (nhân viên đối chiếu theo mã này)."""
        return f"DH{self.id}"

    @property
    def is_awaiting_transfer(self):
        return (self.payment_method == "bank" and self.payment_status == "unpaid"
                and self.status == "pending")


class OrderDetail(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="order_items")
    quantity = models.PositiveIntegerField(default=1, verbose_name="Số lượng")
    size = models.CharField(max_length=20, blank=True, verbose_name="Size")  # MỚI
    price = models.DecimalField(max_digits=12, decimal_places=0, verbose_name="Đơn giá tại thời điểm mua")

    def __str__(self):
        return f"{self.product.name} (x{self.quantity})"


# ===================== MỚI: các model bổ sung =====================

class UserProfile(models.Model):
    """Thông tin mở rộng và vai trò của người dùng (phục vụ phân quyền)."""

    ROLE_CHOICES = (
        ("customer", "Khách hàng"),
        ("staff", "Nhân viên"),
        ("admin", "Quản trị"),
    )

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    role = models.CharField("Vai trò", max_length=20, choices=ROLE_CHOICES, default="customer")
    full_name = models.CharField("Họ tên", max_length=150, blank=True)
    phone = models.CharField("Số điện thoại", max_length=20, blank=True)
    address = models.TextField("Địa chỉ", blank=True)
    updated_at = models.DateTimeField("Cập nhật lần cuối", auto_now=True)

    class Meta:
        verbose_name = "Hồ sơ người dùng"
        verbose_name_plural = "Hồ sơ người dùng"

    def __str__(self):
        return f"{self.user.username} ({self.get_role_display()})"


@receiver(post_save, sender=User)
def create_user_profile(sender, instance, created, raw=False, **kwargs):
    """Tự tạo hồ sơ khi có tài khoản mới (superuser mặc định là quản trị)."""
    if created and not raw:
        UserProfile.objects.get_or_create(
            user=instance,
            defaults={"role": "admin" if instance.is_superuser else "customer"},
        )


class CartItem(models.Model):
    """Giỏ hàng thật (có số lượng, size), tách khỏi UserInteraction."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="cart_items")
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="cart_items")
    quantity = models.PositiveIntegerField("Số lượng", default=1)
    size = models.CharField("Size", max_length=20, blank=True)
    added_at = models.DateTimeField("Thêm lúc", auto_now_add=True)

    class Meta:
        verbose_name = "Mục giỏ hàng"
        verbose_name_plural = "Giỏ hàng"
        unique_together = ("user", "product", "size")
        ordering = ["-added_at"]

    def __str__(self):
        return f"{self.user.username} - {self.product.name} x{self.quantity}"

    @property
    def subtotal(self):
        return self.product.price * self.quantity


class StockMovement(models.Model):
    """Nhật ký nhập/xuất kho (dùng cho quản lý kho và quét QR/IoT)."""

    REASON_CHOICES = (
        ("import", "Nhập kho"),
        ("export", "Xuất kho"),
        ("sale", "Bán hàng"),
        ("adjust", "Điều chỉnh"),
        ("iot_scan", "Quét mã (IoT)"),
    )

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="stock_movements")
    change = models.IntegerField("Thay đổi", help_text="Dương = nhập, âm = xuất")
    reason = models.CharField("Lý do", max_length=20, choices=REASON_CHOICES)
    note = models.CharField("Ghi chú", max_length=255, blank=True)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="stock_movements"
    )
    created_at = models.DateTimeField("Thời điểm", auto_now_add=True)

    class Meta:
        verbose_name = "Nhật ký kho"
        verbose_name_plural = "Nhật ký kho"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.product.name}: {self.change:+d} ({self.get_reason_display()})"