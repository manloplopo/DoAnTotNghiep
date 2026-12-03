import os
import matplotlib.pyplot as plt
from django.core.management.base import BaseCommand
from products.recommendation.evaluate import run_comparison


class Command(BaseCommand):
    help = "Chạy đánh giá và xuất biểu đồ so sánh Precision, Recall, F1 theo các trọng số w"

    def handle(self, *args, **options):
        self.stdout.write("Đang chạy tính toán ma trận và đánh giá mô hình...")
        results = run_comparison(top_k=3, weights=(0.0, 0.3, 0.5, 0.7, 1.0))

        if not results:
            self.stdout.write(self.style.ERROR("Không đủ dữ liệu tương tác để vẽ biểu đồ!"))
            return

        weights = [r["w"] for r in results]
        labels = [f"w={w}\n(CBF)" if w == 0.0 else f"w={w}\n(CF)" if w == 1.0 else f"w={w}\n(Hybrid)" for w in weights]
        precision = [r["precision"] for r in results]
        recall = [r["recall"] for r in results]
        f1 = [r["f1"] for r in results]

        # Vẽ biểu đồ
        plt.figure(figsize=(9, 5))
        plt.plot(labels, precision, marker="o", linewidth=2, color="#0d6efd", label="Precision@3")
        plt.plot(labels, recall, marker="s", linewidth=2, color="#198754", label="Recall@3")
        plt.plot(labels, f1, marker="^", linewidth=2.5, color="#dc3545", label="F1@3 (Tổng hợp)")

        for i, txt in enumerate(f1):
            plt.annotate(f"{txt:.3f}", (labels[i], f1[i] + 0.008), ha="center", fontweight="bold", color="#dc3545")

        plt.title("So sánh hiệu năng gợi ý giữa CBF, CF và Weighted Hybrid (Top-3)", fontsize=13, fontweight="bold", pad=15)
        plt.xlabel("Cấu hình trọng số (w)", fontsize=11, labelpad=10)
        plt.ylabel("Điểm số", fontsize=11)
        plt.grid(True, linestyle="--", alpha=0.6)
        plt.legend(loc="upper right", frameon=True)
        plt.tight_layout()

        output_path = "evaluation_chart.png"
        plt.savefig(output_path, dpi=300)
        plt.close()

        self.stdout.write(self.style.SUCCESS(f"Đã xuất biểu đồ đánh giá thành công: {output_path}"))