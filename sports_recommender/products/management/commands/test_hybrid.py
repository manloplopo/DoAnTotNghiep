from django.core.management.base import BaseCommand

from products.models import Product
from products.recommendation.hybrid import get_hybrid_recommendations


class Command(BaseCommand):
    """In thử top-5 sản phẩm gợi ý theo Weighted Hybrid, có thể tùy
    chỉnh trọng số w để thử nghiệm nhiều cấu hình (phục vụ Chương 3).

    Cách chạy:
        python manage.py test_hybrid
        python manage.py test_hybrid --product_id 1 --w 0.7
    """

    help = "Test thử mô hình Weighted Hybrid Filtering trên terminal"

    def add_arguments(self, parser):
        parser.add_argument("--product_id", type=int, default=None)
        parser.add_argument("--w", type=float, default=0.5,
                             help="Trọng số CF, từ 0.0 đến 1.0 (mặc định 0.5)")

    def handle(self, *args, **options):
        product_id = options["product_id"]
        w = options["w"]

        if product_id is None:
            first = Product.objects.first()
            if not first:
                self.stderr.write(self.style.ERROR("Chưa có sản phẩm nào trong DB."))
                return
            product_id = first.id

        try:
            product = Product.objects.get(id=product_id)
        except Product.DoesNotExist:
            self.stderr.write(self.style.ERROR(f"Không tìm thấy sản phẩm id={product_id}"))
            return

        self.stdout.write(self.style.SUCCESS(
            f"\nSản phẩm gốc: [{product.id}] {product.name} ({product.sport})"
        ))
        self.stdout.write(f"Trọng số: {w:.1f} CF  +  {1 - w:.1f} CBF\n")
        self.stdout.write("Top 5 sản phẩm gợi ý (Weighted Hybrid):")

        results = get_hybrid_recommendations(product_id, top_n=5, w=w)
        if not results:
            self.stdout.write("  (không có kết quả)")
            return

        for pid, score in results:
            name = Product.objects.get(id=pid).name
            self.stdout.write(f"  - [{pid}] {name}  —  điểm hybrid: {score:.3f}")