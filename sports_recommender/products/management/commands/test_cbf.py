from django.core.management.base import BaseCommand

from products.models import Product
from products.recommendation.content_based import get_similar_products


class Command(BaseCommand):
    """In thử top-5 sản phẩm gợi ý (Content-based Filtering) cho một
    sản phẩm bất kỳ, để kiểm tra mô hình hoạt động đúng trước khi
    tích hợp vào giao diện web.

    Cách chạy:
        python manage.py test_cbf
        python manage.py test_cbf --product_id 3
    """

    help = "Test thử mô hình Content-based Filtering trên terminal"

    def add_arguments(self, parser):
        parser.add_argument("--product_id", type=int, default=None)

    def handle(self, *args, **options):
        product_id = options["product_id"]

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
            f"\nSản phẩm gốc: [{product.id}] {product.name} ({product.sport})\n"
        ))
        self.stdout.write("Top 5 sản phẩm gợi ý (Content-based Filtering):")

        results = get_similar_products(product_id, top_n=5)
        if not results:
            self.stdout.write("  (không có kết quả — kiểm tra lại dữ liệu sản phẩm)")
            return

        for pid, name, sport, score in results:
            self.stdout.write(f"  - [{pid}] {name} ({sport})  —  độ tương đồng: {score:.3f}")