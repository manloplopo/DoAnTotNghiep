from django.core.management.base import BaseCommand

from products.recommendation.evaluate import run_comparison


class Command(BaseCommand):
    """Chạy đánh giá định lượng, so sánh CBF (w=0.0), CF (w=1.0) và
    Hybrid ở nhiều mức trọng số khác nhau bằng Precision/Recall/F1@K.

    Đây là kết quả chính dùng cho Chương 3 của báo cáo.

    Cách chạy:
        python manage.py run_evaluation
        python manage.py run_evaluation --top_k 5
    """

    help = "So sánh định lượng CF / CBF / Hybrid bằng Precision, Recall, F1"

    def add_arguments(self, parser):
        parser.add_argument("--top_k", type=int, default=3,
                             help="Số lượng gợi ý xét khi tính Precision/Recall (mặc định 3)")

    def handle(self, *args, **options):
        top_k = options["top_k"]
        results = run_comparison(top_k=top_k)

        if not results:
            self.stderr.write(self.style.ERROR(
                "Không đủ dữ liệu để đánh giá — cần thêm tương tác (chạy generate_interactions)."
            ))
            return

        self.stdout.write(self.style.SUCCESS(
            f"\nSo sánh CF / CBF / Hybrid với Top-{top_k} (leave-one-out)\n"
        ))
        header = f"{'Cấu hình':<22}{'Số user':<10}{'Precision@K':<14}{'Recall@K':<12}{'F1@K':<10}"
        self.stdout.write(header)
        self.stdout.write("-" * len(header))

        for r in results:
            if r["w"] == 0.0:
                label = "Thuần CBF (w=0.0)"
            elif r["w"] == 1.0:
                label = "Thuần CF (w=1.0)"
            else:
                label = f"Hybrid (w={r['w']:.1f})"

            self.stdout.write(
                f"{label:<22}{r['users_evaluated']:<10}"
                f"{r['precision']:<14.3f}{r['recall']:<12.3f}{r['f1']:<10.3f}"
            )

        self.stdout.write(
            "\nGhi chú: Precision/Recall được tính theo phương pháp leave-one-out "
            "(mỗi user giữ lại 1 sản phẩm làm test). Cấu hình có F1@K cao nhất là "
            "phương án nên chọn làm trọng số Hybrid chính thức cho hệ thống."
        )