import csv
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from products.models import Product


class Command(BaseCommand):
    """Nạp dữ liệu sản phẩm mẫu từ file CSV vào database.

    Cách chạy:
        python manage.py import_products
        python manage.py import_products --file data/products_sample.csv
    """

    help = "Import sản phẩm từ file CSV vào bảng Product"

    def add_arguments(self, parser):
        parser.add_argument(
            "--file",
            type=str,
            default="data/products_sample.csv",
            help="Đường dẫn tới file CSV (mặc định: data/products_sample.csv)",
        )

    def handle(self, *args, **options):
        csv_path = Path(settings.BASE_DIR) / options["file"]

        if not csv_path.exists():
            self.stderr.write(self.style.ERROR(f"Không tìm thấy file: {csv_path}"))
            return

        created_count = 0
        with open(csv_path, encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                _, created = Product.objects.get_or_create(
                    name=row["name"],
                    defaults={
                        "sport": row["sport"],
                        "brand": row["brand"],
                        "price": row["price"],
                        "description": row["description"],
                    },
                )
                if created:
                    created_count += 1

        self.stdout.write(
            self.style.SUCCESS(f"Đã nạp {created_count} sản phẩm mới từ {csv_path.name}")
        )
