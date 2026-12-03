import random

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand

from products.models import Product, UserInteraction


class Command(BaseCommand):
    """Sinh dữ liệu hành vi người dùng giả lập (view / favorite / rating)
    để có đủ dữ liệu huấn luyện mô hình gợi ý (CF).

    Mỗi người dùng giả được gán ngẫu nhiên 1-2 môn thể thao "yêu thích".
    Với sản phẩm thuộc môn yêu thích: xác suất tương tác cao, điểm đánh giá
    thiên về cao (4-5 sao) — mô phỏng đúng "gu" của người dùng, giúp CF có
    tín hiệu rõ ràng để học thay vì dữ liệu nhiễu hoàn toàn ngẫu nhiên.

    Cách chạy:
        python manage.py generate_interactions
        python manage.py generate_interactions --users 50
    """

    help = "Sinh dữ liệu UserInteraction giả lập để huấn luyện mô hình gợi ý"

    def add_arguments(self, parser):
        parser.add_argument(
            "--users", type=int, default=30,
            help="Số lượng người dùng giả lập cần tạo (mặc định: 30)",
        )

    def handle(self, *args, **options):
        num_users = options["users"]
        products = list(Product.objects.all())

        if not products:
            self.stderr.write(self.style.ERROR(
                "Chưa có sản phẩm nào trong DB. Chạy 'python manage.py import_products' trước."
            ))
            return

        sports = list({p.sport for p in products})
        interaction_count = 0
        user_count = 0

        for i in range(1, num_users + 1):
            username = f"demo_user{i}"
            user, created = User.objects.get_or_create(username=username)
            if created:
                user.set_unusable_password()
                user.save()
                user_count += 1

            # Mỗi user "thích" 1-2 môn thể thao
            preferred_sports = random.sample(sports, k=random.randint(1, min(2, len(sports))))

            for product in products:
                is_preferred = product.sport in preferred_sports
                view_chance = 0.75 if is_preferred else 0.20

                if random.random() > view_chance:
                    continue  # user không xem sản phẩm này

                UserInteraction.objects.get_or_create(
                    user=user, product=product, action="view",
                )
                interaction_count += 1

                # Xác suất yêu thích và đánh giá cao hơn nếu đúng gu
                favorite_chance = 0.45 if is_preferred else 0.05
                if random.random() < favorite_chance:
                    UserInteraction.objects.get_or_create(
                        user=user, product=product, action="favorite",
                    )
                    interaction_count += 1

                rating_chance = 0.55 if is_preferred else 0.15
                if random.random() < rating_chance:
                    rating = (
                        random.choice([4, 4, 5, 5, 5])  # thiên về cao nếu đúng gu
                        if is_preferred
                        else random.randint(1, 5)  # ngẫu nhiên nếu không đúng gu
                    )
                    UserInteraction.objects.get_or_create(
                        user=user, product=product, action="rating",
                        defaults={"rating_value": rating},
                    )
                    interaction_count += 1

        self.stdout.write(self.style.SUCCESS(
            f"Đã tạo {user_count} người dùng mới và {interaction_count} bản ghi tương tác."
        ))
