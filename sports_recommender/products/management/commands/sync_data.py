import datetime

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand
from django.db import connections
from django.db.utils import Error as DatabaseError

from products.sync import sync_one_way

LOCAL, ONLINE = "local", "online"


class Command(BaseCommand):
    help = ("Đồng bộ dữ liệu giữa CSDL cục bộ (alias 'local', SQLite) và "
            "CSDL trực tuyến (alias 'online': SQL Server 2025 hoặc PostgreSQL, tùy biến môi trường).")

    def add_arguments(self, parser):
        parser.add_argument(
            "--direction", choices=["push", "pull", "both"], default="both",
            help="push: cục bộ -> trực tuyến; pull: trực tuyến -> cục bộ; both: cả hai (mặc định)")
        parser.add_argument(
            "--dry-run", action="store_true",
            help="Chỉ thống kê những gì sẽ thay đổi, không ghi vào CSDL")

    def _log(self, line):
        log_dir = settings.BASE_DIR / "logs"
        log_dir.mkdir(exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(log_dir / "sync.log", "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} | {line}\n")

    def handle(self, *args, **options):
        for alias in (LOCAL, ONLINE):
            if alias not in settings.DATABASES:
                self.stdout.write(self.style.ERROR(
                    f"Chưa khai báo CSDL '{alias}' trong settings.py (xem hướng dẫn Bước 12)."))
                return

        online_engine = settings.DATABASES[ONLINE].get("ENGINE", "")
        try:
            connections[ONLINE].ensure_connection()
        except ImproperlyConfigured as exc:
            if "mssql" in online_engine:
                hint = ('Chưa cài thư viện kết nối SQL Server. Chạy: python -m pip install "mssql-django>=1.8" pyodbc\n'
                        "và cài Microsoft ODBC Driver 18 for SQL Server.")
            else:
                hint = 'Chưa cài thư viện kết nối PostgreSQL. Chạy: python -m pip install "psycopg[binary]"'
            self.stdout.write(self.style.ERROR(f"{hint}\nChi tiết: {exc}"))
            self._log(f"LỖI | thiếu thư viện kết nối CSDL trực tuyến ({online_engine})")
            return
        except DatabaseError as exc:
            msg = str(exc)
            detail = msg.splitlines()[0][:200] if msg else "không rõ"
            low = msg.lower()
            if "password authentication failed" in low:
                self.stdout.write(self.style.ERROR(
                    "Sai mật khẩu PostgreSQL. Trong cửa sổ lệnh này hãy đặt lại biến môi trường rồi chạy lại:\n"
                    '$env:POSTGRES_PASSWORD="mat_khau_cua_ban"'))
            elif "login failed" in low:
                self.stdout.write(self.style.ERROR(
                    "SQL Server từ chối đăng nhập: sai tài khoản/mật khẩu hoặc tài khoản chưa có quyền vào CSDL.\n"
                    "Kiểm tra MSSQL_USER / MSSQL_PASSWORD (để trống MSSQL_USER = đăng nhập bằng tài khoản Windows)."))
            elif "data source name not found" in low or "im002" in low:
                self.stdout.write(self.style.ERROR(
                    "Chưa cài (hoặc sai tên) ODBC Driver. Cài 'ODBC Driver 18 for SQL Server' "
                    "hoặc đặt biến MSSQL_DRIVER cho đúng tên driver đã cài."))
            elif "certificate" in low or "ssl provider" in low:
                self.stdout.write(self.style.ERROR(
                    "Lỗi chứng chỉ TLS khi nối SQL Server. Với máy học tập hãy đặt "
                    'MSSQL_EXTRA_PARAMS="TrustServerCertificate=yes" (mặc định trong settings.py).'))
            elif "cannot open database" in low:
                self.stdout.write(self.style.ERROR(
                    "SQL Server chưa có CSDL này hoặc tài khoản không được phép mở. "
                    "Tạo CSDL trong SSMS (CREATE DATABASE ...) rồi chạy: python manage.py migrate --database online"))
            else:
                self.stdout.write(self.style.WARNING(
                    "Không kết nối được CSDL trực tuyến (có thể đang mất mạng hoặc máy chủ chưa chạy). "
                    "Dữ liệu vẫn an toàn ở CSDL cục bộ và sẽ được đồng bộ ở lần chạy sau.\n"
                    f"Chi tiết: {detail}"))
            self._log(f"BỎ QUA | không kết nối được CSDL trực tuyến ({online_engine}): {detail}")
            return

        direction = options["direction"]
        dry = options["dry_run"]
        passes = []
        if direction in ("push", "both"):
            passes.append((LOCAL, ONLINE, "Đẩy lên (cục bộ -> trực tuyến)"))
        if direction in ("pull", "both"):
            passes.append((ONLINE, LOCAL, "Kéo về (trực tuyến -> cục bộ)"))

        for src, dst, title in passes:
            self.stdout.write(self.style.MIGRATE_HEADING(
                f"\n=== {title}{'  [CHẠY THỬ, KHÔNG GHI]' if dry else ''} ==="))
            try:
                report, warnings = sync_one_way(src, dst, dry_run=dry)
            except Exception as exc:
                self.stdout.write(self.style.ERROR(f"Đồng bộ thất bại, đã hoàn tác: {exc}"))
                self._log(f"LỖI | {title} | {exc}")
                return

            self.stdout.write(f"{'Dữ liệu':<28}{'Thêm mới':>10}{'Cập nhật':>10}{'Giữ bản mới hơn':>17}{'Không đổi':>11}")
            total_changes = 0
            for name, s in report.items():
                total_changes += s["created"] + s["updated"]
                self.stdout.write(
                    f"{name:<28}{s['created']:>10}{s['updated']:>10}{s['kept_newer']:>17}{s['unchanged']:>11}")
            for w in warnings:
                self.stdout.write(self.style.WARNING(f"Cảnh báo: {w}"))

            summary = "; ".join(f"{n}: +{s['created']}/~{s['updated']}" for n, s in report.items())
            self._log(f"{'CHẠY THỬ' if dry else 'OK'} | {title} | {total_changes} thay đổi | "
                      f"{len(warnings)} cảnh báo | {summary} | online={connections[ONLINE].vendor}")

        self.stdout.write(self.style.SUCCESS("\nHoàn tất."))