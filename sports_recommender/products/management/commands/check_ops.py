"""Kiểm tra hệ thống đã ÁP DỤNG sao lưu / khôi phục / đồng bộ chưa (và đang chạy tốt không).  — bản 2

Chỉ ĐỌC, không sửa dữ liệu thật. Tự dò theo dấu vết nên không cần biết tên lệnh/thư mục bạn đặt.
Bản 2: kiểm tra TỪNG CSDL trong settings (kể cả SQL Server), gộp các alias trỏ cùng một CSDL,
đọc cả các module mà lệnh đồng bộ import, nhận ra bản sao lưu thuộc CSDL nào (qua nhật ký).

    python manage.py check_ops                       # kiểm tra nhanh
    python manage.py check_ops --deep                # + thử KHÔI PHỤC bản sao lưu mới nhất vào CSDL tạm
    python manage.py check_ops --deep --report ketqua_kiem_tra.txt
    python manage.py check_ops --backup-dir D:\\SaoLuu --max-age-hours 26

Windows hiển thị tiếng Việt lỗi font? Chạy `chcp 65001` trước, hoặc dùng --report rồi mở file.
"""

import ast
import importlib
import importlib.metadata as md
import importlib.util
import json
import os
import platform
import re
import subprocess
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core import serializers
from django.core.management import BaseCommand, call_command, get_commands
from django.db import connections
from django.db.migrations.executor import MigrationExecutor

OK, WARN, FAIL, INFO = "ĐẠT", "CẢNH BÁO", "KHÔNG ĐẠT", "THÔNG TIN"

BACKUP_KW = ("backup", "sao_luu", "saoluu")
RESTORE_KW = ("restore", "khoi_phuc", "khoiphuc")
SYNC_KW = ("sync", "dong_bo", "dongbo")
BACKUP_EXT = {".json", ".bak", ".sql", ".zip", ".gz", ".dump", ".bacpac", ".trn", ".7z"}
TIME_MODELS = ("Product", "Order", "UserProfile", "Category")          # có updated_at (mục 2.4)
COUNT_MODELS = ("UserInteraction", "StockMovement", "OrderDetail")      # chỉ thêm mới, so số lượng
INFO_MODELS = ("CartItem",)                                             # giỏ hàng: chỉ tham khảo
REQUIRED_IN_BACKUP = [                                                  # theo mục 2.9 của đề cương
    "auth.user", "products.userprofile", "products.category", "products.product",
    "products.userinteraction", "products.cartitem", "products.order",
    "products.orderdetail", "products.stockmovement",
]
SKIP_DIRS = {".git", "venv", ".venv", "env", "node_modules", "__pycache__", "site-packages", "static", "media"}
FAIL_RE = re.compile(r"fail|error|lỗi|thất bại|exception|traceback", re.I)


def _has_kw(text, kws):
    t = text.lower()
    return any(k in t for k in kws)


class Command(BaseCommand):
    help = "Kiểm tra sao lưu / khôi phục / đồng bộ đã được áp dụng và đang hoạt động hay chưa."

    def add_arguments(self, parser):
        parser.add_argument("--backup-dir", help="Thư mục chứa các bản sao lưu (nếu muốn chỉ định).")
        parser.add_argument("--max-age-hours", type=float, default=26,
                            help="Bản sao lưu mới nhất được coi là 'còn mới' nếu không quá số giờ này (mặc định 26).")
        parser.add_argument("--deep", action="store_true",
                            help="Thử khôi phục bản sao lưu mới nhất vào CSDL tạm (không đụng CSDL thật).")
        parser.add_argument("--report", help="Ghi kết quả ra file văn bản.")

    # ================================================================== khung chạy
    def handle(self, *args, **opts):
        self.opts = opts
        self.rows = []
        self.base = Path(getattr(settings, "BASE_DIR", os.getcwd()))
        self.flags = {}
        self.groups = self._alias_groups()                 # [[alias,...], ...] mỗi nhóm = 1 CSDL thật
        self.group_of = {a: "/".join(g) for g in self.groups for a in g}
        self.alias_of_group = {"/".join(g): g[0] for g in self.groups}
        self.alias_map, self.backup_logs = {}, []

        for fn in (self.check_database, self.check_sync, self.check_backup):
            try:
                fn()
            except Exception as exc:
                self.add(fn.__name__, WARN, "Không chạy hết được mục này", [f"{type(exc).__name__}: {exc}"])
        self.verdict()
        self.render()

    def add(self, section, status, title, details=()):
        self.rows.append((section, status, title, list(details)))

    # ================================================================== tiện ích
    def _aliases(self):
        return [a for a in settings.DATABASES if a != "ops_check"]

    def _alias_groups(self):
        groups = {}
        for a in self._aliases():
            c = settings.DATABASES[a]
            key = (c.get("ENGINE"), str(c.get("NAME")), str(c.get("HOST")), str(c.get("PORT")))
            groups.setdefault(key, []).append(a)
        return list(groups.values())

    def _sql_alias(self):
        for g in self.groups:
            if connections[g[0]].vendor == "microsoft":
                return g[0]
        return None

    def _project_commands(self, kws):
        out = []
        for name, app in get_commands().items():
            if not str(app).startswith("django.") and _has_kw(name, kws):
                out.append((name, str(app)))
        return sorted(out)

    def _find_files(self, patterns, roots, depth=3):
        found = {}
        for root in roots:
            root = Path(root)
            if not root.is_dir():
                continue
            base_depth = len(root.parts)
            for dp, dns, fns in os.walk(root):
                dns[:] = [d for d in dns if d not in SKIP_DIRS]
                if len(Path(dp).parts) - base_depth >= depth:
                    dns[:] = []
                for fn in fns:
                    if any(p in fn.lower() for p in patterns):
                        p = Path(dp) / fn
                        found[p.resolve()] = p            # khử trùng lặp theo đường dẫn tuyệt đối
        return sorted(found.values(), key=lambda p: p.stat().st_mtime, reverse=True)

    @staticmethod
    def _age(ts):
        hours = (time.time() - ts) / 3600
        return hours, f"{datetime.fromtimestamp(ts):%d/%m/%Y %H:%M} (cách đây {hours:.1f} giờ)"

    @staticmethod
    def _tail(path, n=3, width=230):
        try:
            lines = [l.strip() for l in Path(path).read_text(encoding="utf-8", errors="ignore").splitlines() if l.strip()]
        except Exception:
            return []
        return [(l if len(l) <= width else l[:width] + "...") for l in lines[-n:]]

    # ================================================================== A. CƠ SỞ DỮ LIỆU
    def check_database(self):
        S = "A. Cơ sở dữ liệu"
        self.add(S, INFO, "Các CSDL cấu hình: " + "; ".join(
            f"{'/'.join(g)} = {connections[g[0]].vendor}" for g in self.groups))
        for g in self.groups:
            if len(g) > 1:
                self.add(S, INFO, f"Các alias {', '.join(g)} cùng trỏ MỘT CSDL: so khớp giữa chúng là vô nghĩa, "
                                  "chỉ có ý nghĩa khi so với CSDL khác")
        has_sql = self._sql_alias() is not None
        self.flags["has_sqlserver"] = has_sql
        if not has_sql:
            self.add(S, WARN, "Không có CSDL nào trong settings dùng SQL Server",
                     ["Bạn nói đã chuyển sang SQL Server 2025: nếu settings chọn CSDL bằng biến môi trường thì",
                      "hãy đặt biến đó (ví dụ trong CMD: set TÊN_BIẾN=giá_trị) rồi chạy lại lệnh này."])
        for g in self.groups:
            self._check_one_db(S, g)
        if all(connections[g[0]].vendor != "postgresql" for g in self.groups):
            self.add(S, INFO, "Nhắc: đề cương (mục 1.3, 2.5.5, 2.8) đang viết PostgreSQL, hiện tại không có "
                              "CSDL nào là PostgreSQL: nên sửa báo cáo cho khớp thực tế")

    def _check_one_db(self, S, g):
        alias, label = g[0], "/".join(g)
        conn, cfg = connections[alias], settings.DATABASES[alias]
        tag = f"[{label}] "
        self.add(S, INFO, f"{tag}{conn.vendor}  (ENGINE={cfg.get('ENGINE')})",
                 [f"Tên CSDL: {cfg.get('NAME')}   Máy chủ: {cfg.get('HOST') or '(cục bộ)'}"])
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
            self.add(S, OK, f"{tag}Kết nối được")
        except Exception as exc:
            self.add(S, FAIL, f"{tag}KHÔNG kết nối được", [str(exc)[:300]])
            return

        if conn.vendor == "microsoft":
            with conn.cursor() as cur:
                cur.execute("SELECT @@VERSION, CAST(SERVERPROPERTY('ProductMajorVersion') AS int)")
                ver, major = cur.fetchone()
            line = ver.splitlines()[0] if ver else "?"
            if major == 17:
                self.add(S, OK, f"{tag}Đang chạy SQL Server 2025 (phiên bản chính 17)", [line])
            else:
                self.add(S, WARN, f"{tag}Phiên bản chính SQL Server là {major}, không phải 17 (SQL Server 2025)", [line])
            self._driver_info(S, tag, cfg)

        try:
            ex = MigrationExecutor(conn)
            plan = ex.migration_plan(ex.loader.graph.leaf_nodes())
            if plan:
                self.add(S, FAIL, f"{tag}Còn {len(plan)} migration CHƯA áp dụng",
                         [f"{m.app_label}.{m.name}" for m, _ in plan[:8]] + [f"→ python manage.py migrate --database {alias}"])
            else:
                self.add(S, OK, f"{tag}Mọi migration đã được áp dụng")
        except Exception as exc:
            self.add(S, WARN, f"{tag}Không kiểm tra được migration", [str(exc)[:200]])

        if conn.features.has_select_for_update:
            self.add(S, OK, f"{tag}Hỗ trợ select_for_update (khóa dòng khi nhiều người đặt hàng cùng lúc)")
        else:
            self.add(S, WARN, f"{tag}KHÔNG hỗ trợ select_for_update: cơ chế chống đặt trùng (mục 2.5.5) không có tác dụng ở CSDL này")

    def _driver_info(self, S, tag, cfg):
        det = []
        try:
            v = md.version("mssql-django")
            nums = tuple(int(x) for x in re.findall(r"\d+", v)[:2])
            det.append(f"mssql-django {v}")
            if nums < (1, 7):
                self.add(S, WARN, f"{tag}mssql-django {v} cũ hơn 1.7 (từ 1.7 mới hỗ trợ chính thức SQL Server 2025)",
                         ["→ pip install -U mssql-django"])
            else:
                self.add(S, OK, f"{tag}mssql-django {v} (hỗ trợ SQL Server 2025)")
        except md.PackageNotFoundError:
            det.append("không đọc được phiên bản mssql-django")
        try:
            det.append(f"pyodbc {md.version('pyodbc')}")
        except md.PackageNotFoundError:
            pass
        det.append(f"ODBC driver: {cfg.get('OPTIONS', {}).get('driver', '(mặc định)')}")
        self.add(S, INFO, f"{tag}Thư viện kết nối", [", ".join(det)])

    # ================================================================== B. ĐỒNG BỘ
    def check_sync(self):
        S = "B. Đồng bộ dữ liệu"
        missing = []
        for name in TIME_MODELS:
            try:
                apps.get_model("products", name)._meta.get_field("updated_at")
            except Exception:
                missing.append(name)
        if missing:
            self.add(S, FAIL, "Thiếu trường updated_at ở: " + ", ".join(missing))
        else:
            self.add(S, OK, "Product, Order, UserProfile, Category đều có updated_at (căn cứ 'bản mới nhất thắng')")

        cmds = self._project_commands(SYNC_KW)
        self.flags["sync_cmd"] = bool(cmds)
        rule_found = False
        if cmds:
            self.add(S, OK, "Có lệnh đồng bộ: " + ", ".join(n for n, _ in cmds))
            for n, a in cmds:
                files, text = self._collect_sources(n, a)
                if not text:
                    continue
                has_upd = "updated_at" in text
                rule_found = rule_found or has_upd
                det = [("có" if has_upd else "KHÔNG") + " dùng updated_at để so sánh",
                       ("có" if "transaction" in text else "không") + " dùng transaction",
                       ("có" if re.search(r"serializ|json", text) else "không") + " dùng gói JSON/serializer",
                       ("có" if re.search(r"log", text, re.I) else "không thấy") + " ghi nhật ký",
                       "đã quét: " + ", ".join(files)]
                self.add(S, OK if has_upd else WARN, f"Nội dung lệnh '{n}' (kèm các module nó import)", det)
        else:
            self.add(S, WARN, "Không thấy management command nào có tên sync/dong_bo",
                     ["Nếu đồng bộ bằng cách khác (API, script riêng, replication...) thì bỏ qua mục này."])
        self.flags["sync_rule"] = rule_found

        multi = len(self.groups) > 1
        self.flags["two_db"] = multi
        if multi:
            self.add(S, OK, f"settings có {len(self.groups)} CSDL khác nhau: " + ", ".join("/".join(g) for g in self.groups))
        else:
            self.add(S, WARN, "settings chỉ có 1 CSDL thật (các alias còn lại trỏ cùng nơi)",
                     ["Mục 2.8 mô tả 2 nơi lưu (cục bộ – trực tuyến)."])

        sync_models = [m for m in apps.get_models() if "sync" in m.__name__.lower()]
        for m in sync_models:
            try:
                cnt = m.objects.count()
                self.add(S, OK if cnt else WARN, f"Bảng {m._meta.label}: {cnt} bản ghi")
            except Exception as exc:
                self.add(S, WARN, f"Không đọc được bảng {m._meta.label}", [str(exc)[:150]])

        logs = [p for p in self._find_files(["sync", "dong_bo", "dongbo"],
                                            [self.base, self.opts.get("backup_dir") or self.base])
                if p.suffix.lower() in {".log", ".txt", ".csv"}][:2]
        newest_log_ok = None
        for p in logs:
            hours, when = self._age(p.stat().st_mtime)
            tail = self._tail(p)
            bad = bool(tail) and bool(FAIL_RE.search(tail[-1]))
            newest_log_ok = (newest_log_ok if newest_log_ok is not None else not bad)
            self.add(S, WARN if bad else OK, f"Nhật ký đồng bộ: {p.name}" + ("  (dòng cuối báo LỖI)" if bad else ""),
                     [f"Cập nhật lần cuối: {when}"] + tail)
        if cmds and not logs and not sync_models:
            self.add(S, WARN, "Chưa thấy bảng hoặc tệp ghi lại lịch sử đồng bộ (mục 2.8.1 bước 3, 2.8.2)")

        if multi:
            self._compare_groups(S)
        else:
            self.flags["in_sync"] = None

    def _collect_sources(self, name, app):
        """Đọc mã nguồn lệnh + các module cùng ứng dụng mà nó import (sâu 2 cấp)."""
        try:
            mod = importlib.import_module(f"{app}.management.commands.{name}")
        except Exception:
            return [], ""
        seen, texts, queue = {}, [], [(Path(mod.__file__), f"{app}.management.commands.{name}", 0)]
        while queue:
            path, modname, depth = queue.pop(0)
            if path in seen or not path.exists():
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            seen[path] = text
            texts.append(text)
            if depth >= 2:
                continue
            pkg = modname.split(".")
            try:
                tree = ast.parse(text)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom):
                    continue
                if node.level:
                    base = pkg[: len(pkg) - node.level] if path.name != "__init__.py" else pkg[: len(pkg) - node.level + 1]
                    abs_mod = ".".join(base + ([node.module] if node.module else []))
                elif node.module and node.module.split(".")[0] == app:
                    abs_mod = node.module
                else:
                    continue
                cands = [abs_mod] + [f"{abs_mod}.{a.name}" for a in node.names]
                for c in cands:
                    try:
                        spec = importlib.util.find_spec(c)
                    except Exception:
                        spec = None
                    if spec and spec.origin and spec.origin.endswith(".py"):
                        queue.append((Path(spec.origin), c, depth + 1))
        return [p.name for p in seen], "\n".join(texts)

    def _compare_groups(self, S):
        base = self.groups[0]
        ba = base[0]
        for other in self.groups[1:]:
            oa, lines, problems, behind = other[0], [], [], []
            bl, ol = "/".join(base), "/".join(other)
            try:
                for name in TIME_MODELS:
                    M = apps.get_model("products", name)
                    a, b = M.objects.using(ba).count(), M.objects.using(oa).count()
                    ma = M.objects.using(ba).order_by("-updated_at").values_list("updated_at", flat=True).first()
                    mb = M.objects.using(oa).order_by("-updated_at").values_list("updated_at", flat=True).first()
                    diff_t = (ma is not None and mb is not None and abs((ma - mb).total_seconds()) >= 1) or ((ma is None) != (mb is None))
                    same = a == b and not diff_t
                    if not same:
                        problems.append(name)
                        if ma and mb and ma > mb:
                            behind.append(ol)
                        elif ma and mb and mb > ma:
                            behind.append(bl)
                    ts = lambda d: d.astimezone().strftime("%d/%m %H:%M:%S") if d else "-"
                    lines.append(f"{name:12} {bl}: {a} bản ghi, mới nhất {ts(ma)} | {ol}: {b} bản ghi, mới nhất {ts(mb)}"
                                 + ("" if same else "   <-- KHÁC"))
                for name in COUNT_MODELS + INFO_MODELS:
                    M = apps.get_model("products", name)
                    a, b = M.objects.using(ba).count(), M.objects.using(oa).count()
                    note = ""
                    if a != b:
                        if name in COUNT_MODELS:
                            problems.append(name)
                            note = "   <-- KHÁC"
                        else:
                            note = "   (giỏ hàng: chỉ tham khảo)"
                    lines.append(f"{name:15} {bl}: {a} bản ghi | {ol}: {b} bản ghi{note}")
            except Exception as exc:
                self.add(S, WARN, f"Không so khớp được '{bl}' với '{ol}'", [str(exc)[:250]])
                self.flags["in_sync"] = None
                continue
            ok = not problems
            self.flags["in_sync"] = ok if self.flags.get("in_sync") is not False else False
            title = f"So khớp '{bl}' với '{ol}': " + ("khớp hoàn toàn" if ok else
                    f"CHƯA khớp ở {', '.join(problems)}" + (f" ('{behind[0]}' đang cũ hơn)" if behind else ""))
            det = lines + ([] if ok else ["→ chạy lệnh đồng bộ của bạn rồi chạy lại check_ops; nếu vẫn lệch, xem nhật ký đồng bộ"])
            self.add(S, OK if ok else WARN, title, det)

    # ================================================================== C. SAO LƯU / KHÔI PHỤC
    def check_backup(self):
        S = "C. Sao lưu và khôi phục"
        b_cmds, r_cmds = self._project_commands(BACKUP_KW), self._project_commands(RESTORE_KW)
        self.backup_cmd_names = [n for n, _ in b_cmds]
        self.flags["backup_cmd"], self.flags["restore_cmd"] = bool(b_cmds), bool(r_cmds)
        self.add(S, OK if b_cmds else WARN, "Lệnh sao lưu: " + (", ".join(self.backup_cmd_names) or "không thấy"))
        self.add(S, OK if r_cmds else WARN, "Lệnh khôi phục: " + (", ".join(n for n, _ in r_cmds) or "không thấy"))

        folder = self._backup_folder()
        files = []
        if folder:
            files = sorted((p for p in Path(folder).rglob("*") if p.is_file() and p.suffix.lower() in BACKUP_EXT),
                           key=lambda p: p.stat().st_mtime, reverse=True)
        self._load_alias_map(folder)
        native = self._native_sqlserver_backups(S)

        latest = {}                                   # nhóm CSDL -> bản mới nhất
        if not folder:
            if not native:
                self.add(S, FAIL, "Không tìm thấy thư mục sao lưu",
                         ["Thử chỉ định: python manage.py check_ops --backup-dir <đường dẫn>"])
        else:
            latest = self._check_files(S, folder, files)

        self._check_logs(S)
        self._check_schedule(S)

        done = set()
        for label, path in latest.items():
            if path in done or path.suffix.lower() != ".json" or len(done) >= 3:
                continue
            done.add(path)
            alias = self.alias_of_group.get(label)
            self._validate_json(S, path, alias)
            if self.opts["deep"]:
                self._restore_dry_run(S, path)
        if self.opts["deep"] and not done and not native:
            self.add(S, WARN, "--deep: không có bản sao lưu .json để thử khôi phục")

    def _backup_folder(self):
        cand = []
        if self.opts.get("backup_dir"):
            cand.append(Path(self.opts["backup_dir"]))
        for k in dir(settings):
            if k.isupper() and "BACKUP" in k:
                v = getattr(settings, k)
                if isinstance(v, (str, Path)) and Path(v).is_dir():
                    cand.append(Path(v))
        for root in (self.base, self.base.parent):
            for n in ("backups", "backup", "Backups", "Backup", "sao_luu", "saoluu", "SaoLuu"):
                cand.append(root / n)
        return next((p for p in cand if p.is_dir()), None)

    def _load_alias_map(self, folder):
        """Đọc nhật ký sao lưu để biết MỖI TỆP thuộc CSDL nào (dựa vào tên alias xuất hiện cùng dòng với tên tệp)."""
        roots = [self.base] + ([folder] if folder else [])
        self.backup_logs = [p for p in self._find_files(["backup", "sao_luu", "saoluu"], roots)
                            if p.suffix.lower() in {".log", ".txt", ".csv"}]
        names = [a for a in self._aliases() if a != "default"]
        for p in self.backup_logs:
            try:
                lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
            except Exception:
                continue
            for line in lines:
                fns = re.findall(r"[\w\-\.]+\.(?:json|bak|sql|zip|gz)", line)
                hit = [a for a in names if re.search(rf"\b{re.escape(a)}\b", line, re.I)]
                if fns and len(hit) == 1:
                    for fn in fns:
                        self.alias_map[fn] = self.group_of[hit[0]]

    def _check_files(self, S, folder, files):
        if not files:
            self.add(S, FAIL, f"Thư mục {folder} KHÔNG có tệp sao lưu nào", [f"(đã tìm đuôi: {', '.join(sorted(BACKUP_EXT))})"])
            return {}
        limit = self.opts["max_age_hours"]
        labels = ["/".join(g) for g in self.groups]
        buckets = {}
        for f in files:
            key = (labels[0] if len(labels) == 1 else self.alias_map.get(f.name)) or "?"
            buckets.setdefault(key, []).append(f)
        mapped = any(k != "?" for k in buckets)

        latest, all_ok = {}, True
        keys = labels if (mapped and len(labels) > 1) else list(buckets)
        for key in keys:
            fl = buckets.get(key, [])
            title_key = f"CSDL '{key}'" if key != "?" else "mọi CSDL (không phân biệt được tệp của CSDL nào)"
            if not fl:
                all_ok = False
                self.add(S, WARN, f"Chưa có bản sao lưu nào của {title_key}")
                continue
            newest = fl[0]
            latest[key] = newest
            hours, when = self._age(newest.stat().st_mtime)
            st = OK if hours <= limit else WARN if hours <= limit * 3 else FAIL
            all_ok = all_ok and st == OK
            sz = newest.stat().st_size
            size_txt = f"{sz / 1048576:.2f} MB" if sz >= 1048576 else f"{sz / 1024:.1f} KB"
            det = [f"Thời điểm: {when}", f"Dung lượng: {size_txt}", f"Ngưỡng 'còn mới': {limit:g} giờ"]
            if st != OK:
                det.append("→ quá hạn: lịch sao lưu có thể KHÔNG chạy đều")
            if sz == 0:
                st = FAIL
                det.append("→ tệp 0 byte: sao lưu hỏng")
            # đều đặn?
            times = sorted((f.stat().st_mtime for f in fl[:6]))
            if len(times) >= 2:
                gaps = [(b - a) / 3600 for a, b in zip(times, times[1:])]
                det.append("Khoảng cách giữa các bản gần đây (giờ): " + ", ".join(f"{g:.0f}" for g in gaps))
            self.add(S, st, f"Bản sao lưu mới nhất của {title_key}: {newest.name}", det)
        self.flags["backup_recent"] = all_ok
        self.add(S, INFO, f"Đang giữ {len(files)} bản (đối chiếu giới hạn số bản giữ lại ở mục 2.9)")

        riskies = [Path(p).resolve() for p in (getattr(settings, "MEDIA_ROOT", ""), getattr(settings, "STATIC_ROOT", "")) if p]
        for g in self.groups:
            c = settings.DATABASES[g[0]]
            if connections[g[0]].vendor == "sqlite" and c.get("NAME"):
                riskies.append(Path(c["NAME"]).resolve().parent)
        fr = Path(folder).resolve()
        inside = sorted({str(r) for r in riskies if fr == r or r in fr.parents})
        if inside:
            self.add(S, WARN, "Thư mục sao lưu nằm TRONG nơi chứa dữ liệu đang chạy: " + ", ".join(inside),
                     ["Mục 2.9 yêu cầu lưu tách biệt: nên đặt sang ổ đĩa/thư mục khác (đặt BACKUP_DIR trong settings)."])
        else:
            self.add(S, OK, f"Thư mục sao lưu tách biệt với dữ liệu đang chạy ({folder})")
        return latest

    def _native_sqlserver_backups(self, S):
        alias = self._sql_alias()
        if not alias:
            return False
        conn, found = connections[alias], False
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT TOP 5 bs.backup_finish_date, bs.type,
                           CAST(bs.backup_size/1048576.0 AS decimal(18,1)), bmf.physical_device_name
                    FROM msdb.dbo.backupset bs
                    JOIN msdb.dbo.backupmediafamily bmf ON bs.media_set_id = bmf.media_set_id
                    WHERE bs.database_name = DB_NAME()
                    ORDER BY bs.backup_finish_date DESC""")
                rows = cur.fetchall()
            if rows:
                found = True
                kinds = {"D": "Full", "I": "Differential", "L": "Log"}
                last = rows[0][0]
                hours = (datetime.now() - last).total_seconds() / 3600
                limit = self.opts["max_age_hours"]
                st = OK if hours <= limit else WARN if hours <= limit * 3 else FAIL
                self.add(S, st, f"SQL Server ({alias}) có lịch sử BACKUP DATABASE, gần nhất {last:%d/%m/%Y %H:%M} "
                                f"(cách đây {hours:.1f} giờ)",
                         [f"{r[0]:%d/%m/%Y %H:%M}  {kinds.get(r[1], r[1]):12} {r[2]} MB  {r[3]}" for r in rows])
                if self.opts["deep"]:
                    self._verify_native(S, conn, rows[0][3])
            else:
                self.add(S, INFO, f"SQL Server ({alias}): msdb không có lịch sử BACKUP DATABASE (bình thường nếu bạn dùng sao lưu JSON)")
        except Exception as exc:
            self.add(S, INFO, f"Không đọc được lịch sử sao lưu gốc của SQL Server ({alias}) (thiếu quyền vào msdb?)", [str(exc)[:200]])
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT name, enabled FROM msdb.dbo.sysjobs WHERE name LIKE '%backup%' OR name LIKE '%sao%'")
                jobs = cur.fetchall()
            if jobs:
                self.add(S, OK, "SQL Server Agent có job sao lưu", [f"{n}  (bật: {'có' if e else 'KHÔNG'})" for n, e in jobs])
                if any(e for _, e in jobs):
                    self.flags["schedule"] = True
        except Exception:
            pass
        return found

    def _verify_native(self, S, conn, path):
        try:
            safe = str(path).replace("'", "''")
            with conn.cursor() as cur:
                cur.execute(f"RESTORE VERIFYONLY FROM DISK = N'{safe}'")
            self.flags["restore_proven"] = True
            self.add(S, OK, "RESTORE VERIFYONLY: bản .bak mới nhất hợp lệ, có thể khôi phục", [str(path)])
        except Exception as exc:
            self.add(S, WARN, "Không chạy được RESTORE VERIFYONLY (thiếu quyền hoặc máy chủ không thấy tệp)", [str(exc)[:200]])

    def _check_logs(self, S):
        models = [m for m in apps.get_models() if "backup" in m.__name__.lower() or "saoluu" in m.__name__.lower()]
        if not self.backup_logs and not models:
            self.add(S, WARN, "Chưa thấy nhật ký sao lưu (tệp .log hoặc bảng BackupLog)",
                     ["Mục 2.9 yêu cầu ghi: thời điểm, tên file, số bản ghi, kết quả."])
            return
        for p in self.backup_logs[:2]:
            tail = self._tail(p)
            bad = bool(tail) and bool(FAIL_RE.search(tail[-1].split("|")[1] if tail[-1].count("|") >= 2 else tail[-1]))
            self.add(S, WARN if bad else OK, f"Nhật ký sao lưu: {p.name}" + ("  (dòng cuối báo LỖI)" if bad else ""),
                     [f"Cập nhật: {self._age(p.stat().st_mtime)[1]}"] + tail)
        for m in models:
            try:
                self.add(S, OK, f"Bảng nhật ký {m._meta.label}: {m.objects.count()} dòng", [f"Dòng mới nhất: {m.objects.order_by('-pk').first()}"])
            except Exception as exc:
                self.add(S, WARN, f"Không đọc được {m._meta.label}", [str(exc)[:150]])

    def _check_schedule(self, S):
        kws = BACKUP_KW + ("backup", "sao")
        names = self.backup_cmd_names
        hits = []
        try:
            if platform.system() == "Windows":
                ps = ("Get-ScheduledTask | ForEach-Object { $i = $_ | Get-ScheduledTaskInfo; "
                      "[pscustomobject]@{Name=$_.TaskName; Run=(($_.Actions | ForEach-Object { $_.Execute + ' ' + $_.Arguments }) -join ';'); "
                      "State=$_.State.ToString(); Last=$i.LastRunTime.ToString('yyyy-MM-dd HH:mm:ss'); Result=$i.LastTaskResult} } "
                      "| ConvertTo-Json -Compress")
                out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                                     text=True, timeout=60, encoding="utf-8", errors="replace").stdout.strip()
                data = json.loads(out) if out else []
                data = [data] if isinstance(data, dict) else data
                for t in data:
                    text = f"{t.get('Name','')} {t.get('Run','')}"
                    # khớp theo tên tác vụ/đường dẫn chứa 'backup', 'sao lưu', hoặc tên lệnh sao lưu (kể cả file .bat/.ps1)
                    if _has_kw(text, kws) or any(n in text for n in names):
                        ok = t.get("Result") == 0
                        hits.append((t["Name"], f"trạng thái {t.get('State')}, chạy lần cuối {t.get('Last')}, "
                                                f"kết quả {t.get('Result')} ({'thành công' if ok else 'KIỂM TRA LẠI'})",
                                     t.get("Run", "")))
            else:
                out = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10).stdout
                for line in out.splitlines():
                    if not line.lstrip().startswith("#") and (_has_kw(line, kws) or any(n in line for n in names)):
                        hits.append(("crontab", line.strip(), ""))
        except FileNotFoundError:
            self.add(S, INFO, "Không đọc được trình lập lịch của hệ điều hành trên máy này")
            return
        except Exception as exc:
            self.add(S, INFO, "Không đọc được lịch tự động", [f"{type(exc).__name__}: {exc}"])
            return
        if hits:
            self.flags["schedule"] = True
            self.add(S, OK, f"Có {len(hits)} lịch tự động liên quan sao lưu",
                     [f"{n}: {d}" + (f"\n             chạy: {r[:160]}" if r else "") for n, d, r in hits])
        elif not self.flags.get("schedule"):
            self.add(S, WARN, "Không thấy lịch tự động (Task Scheduler / cron / SQL Agent) cho việc sao lưu",
                     ["Khả năng cao là bạn đang chạy sao lưu BẰNG TAY. Mục 2.9 yêu cầu chạy tự động mỗi ngày.",
                      "Nếu bạn có lập lịch bằng công cụ khác, hãy kiểm tra lại bằng cách mở Task Scheduler (taskschd.msc)."])

    def _validate_json(self, S, path, alias):
        size = path.stat().st_size
        if size > 400 * 1048576:
            self.add(S, WARN, f"{path.name} quá lớn (>400MB), bỏ qua kiểm tra nội dung")
            return
        text = path.read_text(encoding="utf-8-sig")
        counts, order = Counter(), {}
        try:
            for i, obj in enumerate(serializers.deserialize("json", text)):
                label = obj.object._meta.label_lower
                counts[label] += 1
                order.setdefault(label, i)
        except Exception as exc:
            try:
                json.loads(text)
            except Exception:
                self.add(S, FAIL, f"Bản sao lưu {path.name} KHÔNG đọc được (JSON hỏng)", [str(exc)[:200]])
                return
            self.add(S, WARN, f"{path.name} là JSON hợp lệ nhưng không phải định dạng dumpdata của Django",
                     [f"Lý do: {str(exc)[:150]}", "Dùng lệnh khôi phục của bạn để thử lại thay vì --deep."])
            return
        self.facts_counts = getattr(self, "facts_counts", {})
        self.facts_counts[path] = dict(counts)
        src = f" (CSDL '{self.group_of.get(alias, alias)}')" if alias else ""
        total = sum(counts.values())
        self.add(S, OK if total else FAIL, f"Nội dung {path.name}{src}: {total} bản ghi / {len(counts)} bảng",
                 [f"{k}: {v}" for k, v in sorted(counts.items())])

        def live(label, a):
            try:
                return apps.get_model(label).objects.using(a).count()
            except Exception:
                return 0

        lost, partial, empty = [], [], []
        for label in (m for m in REQUIRED_IN_BACKUP if m not in counts):
            if alias:
                n = live(label, alias)
                (lost if n else empty).append(f"{label}: CSDL '{self.group_of[alias]}' có {n} bản ghi" if n else label)
            else:
                ns = [live(label, g[0]) for g in self.groups]
                if all(ns):
                    lost.append(f"{label}: mọi CSDL đều có dữ liệu ({ns})")
                elif any(ns):
                    partial.append(label)
                else:
                    empty.append(label)
        if lost:
            self.add(S, FAIL, f"{path.name} THIẾU bảng đang có dữ liệu thật (sẽ mất khi khôi phục)", lost)
        else:
            det = []
            if partial:
                det.append("Chỉ một số CSDL có dữ liệu ở bảng: " + ", ".join(partial) + " (bình thường nếu bản này là của CSDL không có dữ liệu bảng đó)")
            if empty:
                det.append("Bảng đang rỗng nên không có trong file: " + ", ".join(empty))
            self.add(S, OK, "Mọi bảng quan trọng theo mục 2.9 đều có trong file (hoặc đang rỗng)", det)

        a = [order.get(k) for k in ("auth.user", "products.product")]
        b = [order.get(k) for k in ("products.userinteraction", "products.order")]
        if all(x is not None for x in a) and any(x is not None for x in b):
            ok = max(a) < min(x for x in b if x is not None)
            self.add(S, OK if ok else WARN,
                     "Thứ tự nạp: người dùng và sản phẩm đứng trước tương tác và đơn hàng" if ok else
                     "Thứ tự trong file: tương tác/đơn hàng đứng TRƯỚC người dùng/sản phẩm (dễ lỗi khóa ngoại khi khôi phục)")

        target = alias or self.groups[0][0]
        diff = []
        for label, n in sorted(counts.items()):
            cur = live(label, target)
            if cur != n:
                diff.append(f"{label}: sao lưu {n} | hiện tại {cur}")
        self.add(S, INFO, f"So với CSDL '{self.group_of.get(target, target)}' hiện tại "
                          "(chênh lệch là bình thường nếu có thao tác sau lúc sao lưu)",
                 diff or ["Số bản ghi đang khớp hoàn toàn"])

    def _restore_dry_run(self, S, path):
        tmpdir = tempfile.mkdtemp(prefix="check_ops_")
        dbfile = os.path.join(tmpdir, "restore_test.sqlite3")
        base_cfg = dict(connections.databases["default"])
        connections.databases["ops_check"] = {
            **base_cfg, "ENGINE": "django.db.backends.sqlite3", "NAME": dbfile, "USER": "", "PASSWORD": "",
            "HOST": "", "PORT": "", "OPTIONS": {}, "CONN_MAX_AGE": 0, "ATOMIC_REQUESTS": False,
            "AUTOCOMMIT": True, "TEST": {}}
        try:
            call_command("migrate", database="ops_check", run_syncdb=True, verbosity=0, interactive=False)
            call_command("loaddata", str(path), database="ops_check", verbosity=0)
            expect = getattr(self, "facts_counts", {}).get(path, {})
            bad = []
            for label, n in expect.items():
                got = apps.get_model(label).objects.using("ops_check").count()
                if got != n:
                    bad.append(f"{label}: file {n} | sau khôi phục {got}")
            if bad:
                self.add(S, FAIL, f"Khôi phục thử {path.name}: số bản ghi KHÔNG khớp file", bad)
            else:
                self.flags["restore_proven"] = True
                self.add(S, OK, f"Khôi phục thử {path.name} THÀNH CÔNG vào CSDL tạm: {sum(expect.values())} bản ghi khớp 100% với file",
                         ["CSDL thật không bị thay đổi"])
        except Exception as exc:
            self.add(S, FAIL, f"Khôi phục thử {path.name} THẤT BẠI", [f"{type(exc).__name__}: {str(exc)[:300]}",
                     "(nếu lỗi do migration viết riêng cho SQL Server, hãy thử bằng lệnh restore của bạn)"])
        finally:
            try:
                connections["ops_check"].close()
            except Exception:
                pass
            try:
                del connections["ops_check"]          # bỏ hẳn kết nối tạm để lần thử sau không dùng lại tệp đã xoá
            except Exception:
                pass
            connections.databases.pop("ops_check", None)
            for f in Path(tmpdir).glob("*"):
                try:
                    f.unlink()
                except OSError:
                    pass
            try:
                os.rmdir(tmpdir)
            except OSError:
                pass

    # ================================================================== kết luận & in ấn
    def verdict(self):
        f = self.flags
        S = "D. Kết luận (suy luận tự động từ dấu vết, chỉ mang tính tham khảo)"
        yn = lambda v: "có" if v else ("chưa thấy" if v is False or v is None else "?")

        b_ok = bool(f.get("backup_cmd")) and bool(f.get("backup_recent")) and bool(f.get("schedule"))
        self.add(S, OK if b_ok else WARN, "Sao lưu đã áp dụng và chạy tự động" if b_ok else "Sao lưu: có nhưng CHƯA đủ (xem chi tiết)", [
            f"có lệnh sao lưu: {yn(f.get('backup_cmd'))}",
            f"mọi CSDL đều có bản sao lưu còn mới: {yn(f.get('backup_recent'))}",
            f"có lịch chạy tự động: {yn(f.get('schedule'))}"])

        r_ok = bool(f.get("restore_cmd")) and bool(f.get("restore_proven"))
        self.add(S, OK if r_ok else WARN, "Khôi phục đã áp dụng và đã chứng minh được" if r_ok else "Khôi phục: chưa chứng minh được", [
            f"có lệnh khôi phục: {yn(f.get('restore_cmd'))}",
            f"khôi phục thử thành công (cần --deep): {yn(f.get('restore_proven'))}"])

        in_sync = f.get("in_sync")
        s_ok = bool(f.get("sync_cmd") and f.get("sync_rule") and f.get("two_db")) and in_sync is not False
        self.add(S, OK if s_ok else WARN, "Đồng bộ đã áp dụng và dữ liệu đang khớp" if s_ok else "Đồng bộ: có nhưng CHƯA đủ (xem chi tiết)", [
            f"có lệnh đồng bộ: {yn(f.get('sync_cmd'))}",
            f"có quy tắc 'bản mới nhất thắng' (updated_at): {yn(f.get('sync_rule'))}",
            f"có từ 2 CSDL khác nhau: {yn(f.get('two_db'))}",
            "dữ liệu giữa các CSDL đang khớp: " + ("có" if in_sync else "CHƯA" if in_sync is False else "không so được")])

    def render(self):
        mark = {OK: "[ĐẠT]     ", WARN: "[CẢNH BÁO]", FAIL: "[KHÔNG ĐẠT]", INFO: "[THÔNG TIN]"}
        out, current = [f"KIỂM TRA SAO LƯU / KHÔI PHỤC / ĐỒNG BỘ (bản 2)   ({datetime.now():%d/%m/%Y %H:%M:%S})", "=" * 78], None
        for section, status, title, details in self.rows:
            if section != current:
                out += ["", section, "-" * len(section)]
                current = section
            out.append(f"{mark[status]} {title}")
            out += [f"             {d}" for d in details]
        cnt = Counter(s for _, s, _, _ in self.rows)
        out += ["", "=" * 78, f"Tổng: {cnt[OK]} đạt, {cnt[WARN]} cảnh báo, {cnt[FAIL]} không đạt, {cnt[INFO]} thông tin"]
        text = "\n".join(out)

        style = {OK: self.style.SUCCESS, WARN: self.style.WARNING, FAIL: self.style.ERROR}
        for line in text.splitlines():
            for st, fn in style.items():
                if line.startswith(mark[st]):
                    line = fn(line)
                    break
            self.stdout.write(line)
        if self.opts.get("report"):
            Path(self.opts["report"]).write_text(text, encoding="utf-8")
            self.stdout.write(f"\nĐã lưu báo cáo: {self.opts['report']}")