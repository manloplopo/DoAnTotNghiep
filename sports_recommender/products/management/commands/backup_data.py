import datetime
import json
import os
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.core import serializers
from django.core.serializers.json import DjangoJSONEncoder
from django.core.management.base import BaseCommand, CommandError

from products.models import (
    CartItem, Category, Order, OrderDetail, Product, StockMovement,
    UserInteraction, UserProfile,
)

# Thứ tự phụ thuộc khóa ngoại: bảng được tham chiếu nằm trước.
# Lệnh khôi phục nạp lại đúng theo thứ tự này (thứ tự được lưu trong file JSON).
BACKUP_MODELS = [
    ("Tài khoản", User),
    ("Hồ sơ người dùng", UserProfile),
    ("Danh mục", Category),
    ("Sản phẩm", Product),
    ("Hành vi người dùng", UserInteraction),
    ("Giỏ hàng", CartItem),
    ("Đơn hàng", Order),
    ("Chi tiết đơn hàng", OrderDetail),
    ("Nhật ký kho", StockMovement),
]


class FullPrecisionEncoder(DjangoJSONEncoder):
    """Giữ nguyên độ chính xác micro giây của thời gian.

    DjangoJSONEncoder mặc định cắt thời gian về mili giây. Nếu khôi phục từ file đó thì
    created_at / updated_at lệch dưới 1 mili giây so với CSDL còn lại và lệnh đồng bộ
    sẽ coi bản ghi là "mới" hoặc "khác" (gây trùng lặp)."""

    def default(self, o):
        if isinstance(o, datetime.datetime):
            r = o.isoformat()
            if r.endswith("+00:00"):
                r = r.removesuffix("+00:00") + "Z"
            return r
        return super().default(o)


def get_backup_dir(custom=None):
    """Thư mục sao lưu: tách riêng khỏi CSDL đang chạy (mặc định BASE_DIR/backups)."""
    if custom:
        return Path(custom)
    return Path(getattr(settings, "BACKUP_DIR", settings.BASE_DIR / "backups"))


def write_log(line):
    log_dir = settings.BASE_DIR / "logs"
    log_dir.mkdir(exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(log_dir / "backup.log", "a", encoding="utf-8") as fh:
        fh.write(f"{stamp} | {line}\n")


class Command(BaseCommand):
    help = ("Sao lưu dữ liệu quan trọng (tài khoản, sản phẩm, hành vi, giỏ hàng, đơn hàng, "
            "nhật ký kho) ra file JSON đặt tên theo thời gian, lưu trong thư mục backups/.")

    def add_arguments(self, parser):
        parser.add_argument("--database", default="local",
                            help="Alias CSDL cần sao lưu (mặc định: local)")
        parser.add_argument("--keep", type=int, default=7,
                            help="Số bản sao lưu gần nhất được giữ lại (mặc định: 7)")
        parser.add_argument("--output-dir", default=None,
                            help="Thư mục lưu file sao lưu (mặc định: backups/ cạnh manage.py)")

    def handle(self, *args, **options):
        db = options["database"]
        keep = options["keep"]
        if db not in settings.DATABASES:
            raise CommandError(f"Chưa khai báo CSDL '{db}' trong settings.py")
        if keep < 1:
            raise CommandError("--keep phải >= 1")

        backup_dir = get_backup_dir(options["output_dir"])
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        final = backup_dir / f"backup_{stamp}.json"
        tmp = backup_dir / f"backup_{stamp}.json.tmp"

        try:
            backup_dir.mkdir(parents=True, exist_ok=True)
            counts, objects = {}, []
            for label, model in BACKUP_MODELS:
                rows = list(model.objects.using(db).order_by("pk"))
                counts[label] = len(rows)
                objects.extend(rows)

            # Ghi ra file tạm, kiểm tra đọc lại được rồi mới đổi tên thành file chính thức,
            # để một lần sao lưu lỗi không để lại file hỏng được coi là "bản mới nhất".
            with open(tmp, "w", encoding="utf-8") as fh:
                serializers.serialize("json", objects, stream=fh, ensure_ascii=False, indent=2,
                                      cls=FullPrecisionEncoder)
            with open(tmp, "r", encoding="utf-8") as fh:
                written = len(json.load(fh))
            if written != len(objects):
                raise RuntimeError(f"file ghi ra có {written} bản ghi, kỳ vọng {len(objects)}")
            os.replace(tmp, final)
        except Exception as exc:
            if tmp.exists():
                tmp.unlink()
            detail = (str(exc).splitlines() or ["không rõ"])[0][:200]
            write_log(f"LỖI | sao lưu {db} | {detail}")
            raise CommandError(f"Sao lưu thất bại: {detail}") from exc

        # Chỉ giữ lại một số bản gần nhất (tên file chứa thời gian nên sắp theo tên là theo thời gian)
        files = sorted(backup_dir.glob("backup_*.json"))
        removed = files[:-keep] if len(files) > keep else []
        for old in removed:
            old.unlink()

        total = len(objects)
        size_kb = final.stat().st_size / 1024
        self.stdout.write(self.style.MIGRATE_HEADING(f"\n=== Sao lưu CSDL '{db}' ==="))
        for label, n in counts.items():
            self.stdout.write(f"{label:<28}{n:>10}")
        self.stdout.write(f"{'Tổng số bản ghi':<28}{total:>10}")
        self.stdout.write(self.style.SUCCESS(
            f"\nĐã tạo {final} ({size_kb:.0f} KB). "
            f"Giữ {min(len(files), keep)} bản gần nhất, xóa {len(removed)} bản cũ."))

        summary = "; ".join(f"{k}: {v}" for k, v in counts.items())
        write_log(f"OK | sao lưu {db} | {final.name} | {total} bản ghi | {size_kb:.0f} KB | "
                  f"xóa {len(removed)} bản cũ | {summary}")