from django.contrib import admin

from .models import (
    CartItem, Category, Order, OrderDetail, Product, StockMovement,
    UserInteraction, UserProfile,
)


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "product_count", "updated_at")
    search_fields = ("name",)

    @admin.display(description="Số sản phẩm")
    def product_count(self, obj):
        return obj.products.count()


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "sport", "brand", "price", "stock", "sku")
    list_filter = ("category", "sport", "brand")
    search_fields = ("name", "description", "sku")
    list_select_related = ("category",)

    def save_model(self, request, obj, form, change):
        old_stock = 0
        if change:
            old_stock = Product.objects.filter(pk=obj.pk).values_list("stock", flat=True).first() or 0
        super().save_model(request, obj, form, change)
        delta = obj.stock - old_stock
        if delta != 0:
            StockMovement.objects.create(
                product=obj, change=delta, reason="adjust",
                note="Điều chỉnh trong trang quản trị", created_by=request.user)


@admin.register(UserInteraction)
class UserInteractionAdmin(admin.ModelAdmin):
    list_display = ("user", "product", "action", "rating_value", "created_at")
    list_filter = ("action",)


class OrderDetailInline(admin.TabularInline):
    model = OrderDetail
    extra = 0


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "customer_name", "user", "total_amount", "status", "payment_method", "created_at")
    list_filter = ("status", "payment_method")
    search_fields = ("customer_name", "phone")
    inlines = [OrderDetailInline]


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "role", "full_name", "phone")
    list_filter = ("role",)
    search_fields = ("user__username", "full_name", "phone")


@admin.register(CartItem)
class CartItemAdmin(admin.ModelAdmin):
    list_display = ("user", "product", "quantity", "size", "added_at")


@admin.register(StockMovement)
class StockMovementAdmin(admin.ModelAdmin):
    list_display = ("product", "change", "reason", "created_by", "created_at")
    list_filter = ("reason",)