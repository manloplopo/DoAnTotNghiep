import csv
from collections import OrderedDict
from statistics import mean, stdev

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from django.core.management.base import BaseCommand

from products.models import Product, UserInteraction
from products.recommendation.evaluate import run_full_evaluation, run_rmse


def _label_w(w):
    if w == 0.0:
        return "CBF thuần (w=0)"
    if w == 1.0:
        return "CF thuần (w=1)"
    return f"Hybrid (w={w})"


def _stat(values):
    return mean(values), (stdev(values) if len(values) > 1 else 0.0)


class Command(BaseCommand):
    help = ("Đánh giá toàn diện: Precision/Recall/F1 (CBF, CF, Hybrid, baseline) "
            "và RMSE (Surprise); xuất bảng CSV và biểu đồ.")

    def add_arguments(self, parser):
        parser.add_argument("--k", type=int, default=3, help="Top-K (mặc định 3)")
        parser.add_argument("--seeds", type=int, default=5,
                            help="Số lần chạy với các cách chia dữ liệu khác nhau (mặc định 5)")
        parser.add_argument("--source", choices=["auto", "rating", "score"], default="auto",
                            help="Nguồn điểm cho RMSE: đánh giá sao thật hay điểm quy đổi")

    def handle(self, *args, **options):
        k, n_seeds, source = options["k"], options["seeds"], options["source"]

        # ---------- Thống kê dữ liệu (dùng cho phần mô tả dữ liệu ở Chương 3) ----------
        total_inter = UserInteraction.objects.count()
        pairs = UserInteraction.objects.values("user_id", "product_id").distinct().count()
        n_users = UserInteraction.objects.values("user_id").distinct().count()
        n_items = Product.objects.count()
        n_rating = UserInteraction.objects.filter(action="rating").count()
        sparsity = 1 - pairs / (n_users * n_items) if n_users and n_items else 0
        self.stdout.write(
            f"Dữ liệu: {n_users} người dùng, {n_items} sản phẩm, {total_inter} tương tác "
            f"({pairs} cặp người dùng - sản phẩm), {n_rating} đánh giá sao, độ thưa {sparsity:.1%}")

        rank = OrderedDict()
        users_eval = []
        rmse = OrderedDict()
        rmse_info = None

        for seed in range(1, n_seeds + 1):
            self.stdout.write(f"Đang chạy lần {seed}/{n_seeds}...")
            res = run_full_evaluation(top_k=k, seed=seed)
            if res is None:
                self.stdout.write(self.style.ERROR("Không đủ dữ liệu tương tác để đánh giá."))
                return

            entries = [(_label_w(r["w"]), r) for r in res["sweep"]]
            entries.append(("Phổ biến (baseline)", res["popular"]))
            entries.append(("Ngẫu nhiên (baseline)", res["random"]))
            for name, r in entries:
                if r is None:
                    continue
                d = rank.setdefault(name, {"precision": [], "recall": [], "f1": []})
                for key in d:
                    d[key].append(r[key])
            if res["sweep"]:
                users_eval.append(res["sweep"][0]["users_evaluated"])

            rm = run_rmse(seed=seed, source=source)
            if rm:
                rmse_info = rm
                for item in rm["results"]:
                    rmse.setdefault(item["model"], []).append(item["rmse"])

        if not rank:
            self.stdout.write(self.style.ERROR("Không có kết quả để hiển thị."))
            return

        # ---------- Bảng Precision / Recall / F1 ----------
        self.stdout.write(f"\n=== PRECISION / RECALL / F1 @{k} (trung bình {n_seeds} lần chạy, "
                          f"~{round(mean(users_eval))} người dùng kiểm tra mỗi lần) ===")
        self.stdout.write(f"{'Mô hình':<26}{'Precision':>11}{'Recall':>9}{'F1':>9}  Độ lệch chuẩn F1")
        rows = []
        for name, d in rank.items():
            p, _ = _stat(d["precision"])
            r, _ = _stat(d["recall"])
            f, fs = _stat(d["f1"])
            rows.append((name, p, r, f, fs))
            self.stdout.write(f"{name:<26}{p:>11.3f}{r:>9.3f}{f:>9.3f}  ±{fs:.3f}")

        model_rows = [r for r in rows if "baseline" not in r[0]]
        pop = next((r for r in rows if r[0].startswith("Phổ biến")), None)
        if model_rows and pop:
            best = max(model_rows, key=lambda r: r[3])
            if pop[3] > 0:
                gain = (best[3] - pop[3]) / pop[3] * 100
                self.stdout.write(
                    f"\nMô hình tốt nhất: {best[0]} (F1 = {best[3]:.3f}), "
                    f"{'cao hơn' if gain >= 0 else 'thấp hơn'} baseline phổ biến {abs(gain):.1f}%.")
            else:
                self.stdout.write(f"\nMô hình tốt nhất: {best[0]} (F1 = {best[3]:.3f}).")

        with open("evaluation_results.csv", "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["model", "precision", "recall", "f1_mean", "f1_std", "runs"])
            for name, p, r, f, fs in rows:
                writer.writerow([name, round(p, 4), round(r, 4), round(f, 4), round(fs, 4), n_seeds])

        # Biểu đồ F1
        order = sorted(range(len(rows)), key=lambda i: rows[i][3])
        colors = ["#adb5bd" if "baseline" in rows[i][0] else "#0d6efd" for i in order]
        plt.figure(figsize=(9, 5.5))
        plt.barh([rows[i][0] for i in order], [rows[i][3] for i in order],
                 xerr=[rows[i][4] for i in order], color=colors, capsize=3)
        for pos, i in enumerate(order):
            plt.text(rows[i][3] + rows[i][4] + 0.002, pos, f"{rows[i][3]:.3f}", va="center")
        plt.xlabel(f"F1@{k} (trung bình {n_seeds} lần chạy)")
        plt.title("So sánh F1 giữa CBF, CF, Hybrid và phương án cơ sở", fontweight="bold")
        plt.grid(True, axis="x", linestyle="--", alpha=0.5)
        plt.tight_layout()
        plt.savefig("evaluation_f1.png", dpi=300)
        plt.close()

        # ---------- Bảng RMSE ----------
        if rmse_info:
            source_text = ("đánh giá sao thật" if rmse_info["source"] == "rating"
                           else "điểm quan tâm quy đổi từ hành vi (thang 1-5)")
            self.stdout.write(f"\n=== RMSE (nguồn điểm: {source_text}; "
                              f"{rmse_info['n_train']} mẫu train, {rmse_info['n_test']} mẫu test) ===")
            rmse_rows = []
            for name, values in rmse.items():
                m, s = _stat(values)
                rmse_rows.append((name, m, s))
                self.stdout.write(f"{name:<46}{m:>8.3f}  ±{s:.3f}")

            with open("rmse_results.csv", "w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(["model", "rmse_mean", "rmse_std", "runs", "source"])
                for name, m, s in rmse_rows:
                    writer.writerow([name, round(m, 4), round(s, 4), n_seeds, rmse_info["source"]])

            order = sorted(range(len(rmse_rows)), key=lambda i: -rmse_rows[i][1])
            colors = ["#adb5bd" if "baseline" in rmse_rows[i][0].lower() else "#198754" for i in order]
            plt.figure(figsize=(9, 4.5))
            plt.barh([rmse_rows[i][0] for i in order], [rmse_rows[i][1] for i in order],
                     xerr=[rmse_rows[i][2] for i in order], color=colors, capsize=3)
            for pos, i in enumerate(order):
                plt.text(rmse_rows[i][1] + rmse_rows[i][2] + 0.01, pos, f"{rmse_rows[i][1]:.3f}", va="center")
            plt.xlabel("RMSE (càng nhỏ càng tốt)")
            plt.title("So sánh RMSE các mô hình dự đoán điểm", fontweight="bold")
            plt.grid(True, axis="x", linestyle="--", alpha=0.5)
            plt.tight_layout()
            plt.savefig("evaluation_rmse.png", dpi=300)
            plt.close()
        else:
            self.stdout.write(self.style.WARNING("\nKhông đủ dữ liệu (cần ít nhất 50 cặp) để tính RMSE."))

        self.stdout.write(self.style.SUCCESS(
            "\nĐã xuất: evaluation_results.csv, evaluation_f1.png, rmse_results.csv, evaluation_rmse.png"))