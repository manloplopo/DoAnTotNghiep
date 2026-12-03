import json
from pathlib import Path

from django.conf import settings
from django.core import serializers
from django.core.management.base import BaseCommand, CommandError
from django.core.management.color import no_style
from django.db import connections, transaction

from products.management.commands.backup_data import (
    BACKUP_MODELS, get_backup_dir, write_log,
)


class Command(BaseCommand):
    help = ("Khôi phục dữ liệu từ file sao lưu JSON (mặc định: bản mới nhất trong backups/). "
            "Bản ghi đang thiếu được thêm lại, bản ghi đã có được ghi đè bằng giá trị trong bản sao lưu; "
            "bản ghi tạo sau thời điểm sao lưu được giữ nguyên.")

    def add_arguments(self, parser):
        parser.add_argument("--file", default=None,
                            help="File sao lưu cần nạp (đường dẫn hoặc tên file trong backups/). "
                                 "Bỏ trống = bản mới nhất")
        parser.add_argument("--database", default="local",
                            help="Alias CSDL cần khôi phục (mặc định: local)")
        parser.add_argument("--dry-run", action="store_true",
                            help="Chỉ thống kê những gì sẽ được khôi phục, không ghi vào CSDL")
        parser.add_argument("--yes", action="store_true",
                            help="Bỏ qua bước hỏi xác nhận")

    def _resolve_file(self, name):
        backup_dir = get_backup_dir()
        if name:
            path = Path(name)
            if not path.exists():
                path = backup_dir / name
            if not path.exists():
                raise CommandError(f"Không tìm thấy file sao lưu: {name}")
            return path
        files = sorted(backup_dir.glob("backup_*.json"))
        if not files:
            raise CommandError(f"Chưa có bản sao lưu nào trong {backup_dir}. Hãy chạy: python manage.py backup_data")
        return files[-1]

    def handle(self, *args, **options):
        db = options["database"]
        dry = options["dry_run"]
        if db not in settings.DATABASES:
            raise CommandError(f"Chưa khai báo CSDL '{db}' trong settings.py")

        path = self._resolve_file(options["file"])
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
            json.loads(text)  # kiểm tra file không hỏng trước khi đụng vào CSDL
            objects = list(serializers.deserialize("json", text, using=db))
        except Exception as exc:
            detail = (str(exc).splitlines() or ["không rõ"])[0][:200]
            if not dry:
                write_log(f"LỖI | khôi phục {db} | {path.name} | file sao lưu không đọc được: {detail}")
            raise CommandError(f"File sao lưu không hợp lệ: {detail}") from exc

        # Thống kê: bản ghi nào đang thiếu (sẽ thêm lại), bản ghi nào đã có (sẽ ghi đè)
        label_of = {model: label for label, model in BACKUP_MODELS}
        stats, models_used = {}, []
        existing = {}
        for obj in objects:
            model = obj.object.__class__
            if model not in existing:
                existing[model] = set(model._default_manager.using(db).values_list("pk", flat=True))
                models_used.append(model)
                stats[model] = {"total": 0, "missing": 0, "present": 0}
            stats[model]["total"] += 1
            key = "present" if obj.object.pk in existing[model] else "missing"
            stats[model][key] += 1

        title = f"Khôi phục vào CSDL '{db}' từ {path.name}"
        self.stdout.write(self.style.MIGRATE_HEADING(f"\n=== {title}{'  [CHẠY THỬ, KHÔNG GHI]' if dry else ''} ==="))
        self.stdout.write(f"{'Dữ liệu':<28}{'Trong file':>12}{'Thêm lại':>12}{'Ghi đè':>10}")
        tot = {"total": 0, "missing": 0, "present": 0}
        for model in models_used:
            s = stats[model]
            for k in tot:
                tot[k] += s[k]
            self.stdout.write(
                f"{label_of.get(model, model._meta.label):<28}{s['total']:>12}{s['missing']:>12}{s['present']:>10}")
        self.stdout.write(f"{'Tổng':<28}{tot['total']:>12}{tot['missing']:>12}{tot['present']:>10}")

        summary = f"thêm lại {tot['missing']}, ghi đè {tot['present']}"
        if dry:
            write_log(f"CHẠY THỬ | khôi phục {db} | {path.name} | {tot['total']} bản ghi | {summary}")
            self.stdout.write(self.style.SUCCESS("\nChạy thử xong, chưa ghi gì vào CSDL."))
            return

        if not options["yes"]:
            self.stdout.write(self.style.WARNING(
                f"\nCẢNH BÁO: {tot['present']} bản ghi hiện có trong '{db}' sẽ bị ghi đè bằng giá trị trong bản sao lưu."))
            if input("Gõ 'yes' để tiếp tục: ").strip().lower() != "yes":
                self.stdout.write("Đã hủy, không có gì thay đổi.")
                return

        conn = connections[db]
        try:
            with transaction.atomic(using=db):
                for obj in objects:
                    obj.save(using=db)
                conn.check_constraints(table_names=[m._meta.db_table for m in models_used])
                # PostgreSQL: các id được nạp tường minh không làm tăng bộ đếm tự động -> đặt lại
                reset_sql = conn.ops.sequence_reset_sql(no_style(), models_used)
                if reset_sql:
                    with conn.cursor() as cursor:
                        for sql in reset_sql:
                            cursor.execute(sql)
        except Exception as exc:
            detail = (str(exc).splitlines() or ["không rõ"])[0][:200]
            write_log(f"LỖI | khôi phục {db} | {path.name} | đã hoàn tác: {detail}")
            raise CommandError(f"Khôi phục thất bại, đã hoàn tác toàn bộ: {detail}") from exc

        write_log(f"OK | khôi phục {db} | {path.name} | {tot['total']} bản ghi | {summary}")
        self.stdout.write(self.style.SUCCESS(f"\nĐã khôi phục {tot['total']} bản ghi ({summary})."))