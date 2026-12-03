from django.core.management.base import BaseCommand
from products.models import Product

# Danh sách URL ảnh thể thao mẫu chất lượng cao
SPORT_IMAGE_POOLS = {
    "bong_da": [
        "https://images.unsplash.com/photo-1579952363873-27f3bade9f55?w=500&auto=format&fit=crop&q=80",
        "https://images.unsplash.com/photo-1511886929837-354d827aae26?w=500&auto=format&fit=crop&q=80",
        "https://images.unsplash.com/photo-1508098682722-e99c43a406b2?w=500&auto=format&fit=crop&q=80",
        "https://images.unsplash.com/photo-1560272564-c83b66b1ad12?w=500&auto=format&fit=crop&q=80",
    ],
    "cau_long": [
        "https://images.unsplash.com/photo-1626224583764-f87db24ac4ea?w=500&auto=format&fit=crop&q=80",
        "https://images.unsplash.com/photo-1613918108466-292b78a8ef95?w=500&auto=format&fit=crop&q=80",
        "https://images.unsplash.com/photo-1521537634581-0dced2fed2a8?w=500&auto=format&fit=crop&q=80",
    ],
    "chay_bo": [
        "https://images.unsplash.com/photo-1542291026-7eec264c27ff?w=500&auto=format&fit=crop&q=80",
        "https://images.unsplash.com/photo-1461896836934-ffe607ba8211?w=500&auto=format&fit=crop&q=80",
        "https://images.unsplash.com/photo-1595950653106-6c9ebd614d3a?w=500&auto=format&fit=crop&q=80",
        "https://images.unsplash.com/photo-1491553895911-0055eca6402d?w=500&auto=format&fit=crop&q=80",
    ],
    "gym": [
        "https://images.unsplash.com/photo-1583454110551-21f2fa2afe61?w=500&auto=format&fit=crop&q=80",
        "https://images.unsplash.com/photo-1517838277536-f5f99be501cd?w=500&auto=format&fit=crop&q=80",
        "https://images.unsplash.com/photo-1584735935682-2f2b69dff9d2?w=500&auto=format&fit=crop&q=80",
        "https://images.unsplash.com/photo-1534438327276-14e5300c3a48?w=500&auto=format&fit=crop&q=80",
    ],
    "tennis": [
        "https://images.unsplash.com/photo-1622279457486-62dcc4a431d6?w=500&auto=format&fit=crop&q=80",
        "https://images.unsplash.com/photo-1595435934249-5df7ed86e1c0?w=500&auto=format&fit=crop&q=80",
        "https://images.unsplash.com/photo-1554068865-24cecd4e34b8?w=500&auto=format&fit=crop&q=80",
    ],
}

DEFAULT_IMAGE = "https://images.unsplash.com/photo-1517649763962-0c623266ddc0?w=500&auto=format&fit=crop&q=80"


class Command(BaseCommand):
    help = "Tự động gán URL ảnh mẫu vào các sản phẩm chưa có ảnh."

    def handle(self, *args, **options):
        products = Product.objects.all()
        updated_count = 0

        for p in products:
            if not p.image_url:
                pool = SPORT_IMAGE_POOLS.get(p.sport, [DEFAULT_IMAGE])
                # Phân bổ đều ảnh theo id sản phẩm
                p.image_url = pool[p.id % len(pool)]
                p.save(update_fields=["image_url"])
                updated_count += 1

        self.stdout.write(
            self.style.SUCCESS(f"✓ Đã cập nhật ảnh thành công cho {updated_count} sản phẩm!")
        )