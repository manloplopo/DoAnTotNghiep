"""Chẩn đoán vì sao hai CSDL (local và online) không khớp sau khi đồng bộ. Chỉ ĐỌC, không sửa gì.

    python manage.py sync_diagnose
    python manage.py sync_diagnose --source local --target online --report chan_doan_dong_bo.txt

Dùng đúng cách nhận diện bản ghi của products/sync.py để chỉ ra: sản phẩm trùng khóa tự nhiên,
dòng hành vi / nhật ký kho mà đồng bộ KHÔNG thể sao chép sang bên kia, và vì sao.
"""

from collections import Counter, defaultdict
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from products.models import Product, StockMovement, UserInteraction
from products.sync import _pkey, _sec


class Command(BaseCommand):
    help = "Chẩn đoán chênh lệch giữa hai CSDL của lệnh sync_data (chỉ đọc)."

    def add_arguments(self, parser):
        parser.add_argument("--source", default="local", help="CSDL nguồn (mặc định: local)")
        parser.add_argument("--target", default="online", help="CSDL đích (mặc định: online)")
        parser.add_argument("--limit", type=int, default=8, help="Số dòng mẫu tối đa cho mỗi mục")
        parser.add_argument("--report", help="Lưu kết quả ra tệp văn bản")

    # ---------------------------------------------------------------- tiện ích
    def handle(self, *args, **opts):
        src, dst, lim = opts["source"], opts["target"], opts["limit"]
        for a in (src, dst):
            try:
                connections[a].ensure_connection()
            except Exception as exc:
                raise CommandError(f"Không kết nối được CSDL '{a}': {str(exc).splitlines()[0][:200]}")
        out = []
        P = out.append
        P(f"CHẨN ĐOÁN ĐỒNG BỘ: '{src}' ({connections[src].vendor}) → '{dst}' ({connections[dst].vendor})")
        P("=" * 78)
        causes = []

        # ---- 1) Sản phẩm
        pk, names, dup = {}, {}, {}
        for alias in (src, dst):
            rows = list(Product.objects.using(alias).values("id", "sku", "name", "brand", "updated_at"))
            pk[alias] = {r["id"]: _pkey(r["sku"], r["name"], r["brand"]) for r in rows}
            names[alias] = {r["id"]: r["name"] for r in rows}
            groups = defaultdict(list)
            for r in rows:
                groups[pk[alias][r["id"]]].append(r)
            dup[alias] = {k: v for k, v in groups.items() if len(v) > 1}
            P(f"\n[Sản phẩm] '{alias}': {len(rows)} dòng, {len(groups)} khóa tự nhiên khác nhau")
            if dup[alias]:
                extra = sum(len(v) - 1 for v in dup[alias].values())
                P(f"  CÓ {len(dup[alias])} nhóm sản phẩm TRÙNG khóa tự nhiên ({extra} dòng thừa). "
                  "Đồng bộ coi chúng là MỘT sản phẩm nên dòng thừa không bao giờ sang được bên kia:")
                for k, v in list(dup[alias].items())[:lim]:
                    P("   - " + " | ".join(f"id={r['id']} sku={r['sku']!r} tên={r['name']!r}" for r in v))
                causes.append(f"'{alias}' có {extra} sản phẩm trùng khóa tự nhiên (cùng SKU không phân biệt hoa/thường/khoảng trắng, "
                              "hoặc cùng tên+hãng khi không có SKU): xem lệnh repair_sync_duplicates hoặc sửa SKU")
        only_src = set(pk[src].values()) - set(pk[dst].values())
        only_dst = set(pk[dst].values()) - set(pk[src].values())
        P(f"  Khóa chỉ có ở '{src}': {len(only_src)} | chỉ có ở '{dst}': {len(only_dst)}")
        for k in list(only_src)[:lim]:
            P(f"   - chỉ ở '{src}': {k}")
        if only_src:
            causes.append(f"{len(only_src)} sản phẩm ở '{src}' chưa có ở '{dst}': lần đồng bộ tới sẽ tạo")

        # ---- 2) Hành vi người dùng
        cnt = {}
        for alias in (src, dst):
            c = Counter()
            for username, pid, action, created_at in UserInteraction.objects.using(alias).values_list(
                    "user__username", "product_id", "action", "created_at"):
                c[(username, pk[alias].get(pid), action, _sec(created_at))] += 1
            cnt[alias] = c
            distinct3 = len({k[:3] for k in c})
            P(f"\n[Hành vi] '{alias}': {sum(c.values())} dòng, chỉ {distinct3} bộ (người dùng, sản phẩm, hành vi) khác nhau")
        need = Counter()
        for k, n in cnt[src].items():
            if n > cnt[dst].get(k, 0):
                need[k] = n - cnt[dst].get(k, 0)
        P(f"  Số dòng ở '{src}' mà '{dst}' còn thiếu (theo cách đếm mới): {sum(need.values())}")
        by_action = Counter()
        for k, n in need.items():
            by_action[k[2]] += n
        if by_action:
            P("  Theo loại hành vi: " + ", ".join(f"{a}: {n}" for a, n in by_action.items()))
        for k, n in list(need.items())[:lim]:
            P(f"   - {k[0]} | {k[1]} | {k[2]} | {k[3]:%d/%m %H:%M:%S}  (thiếu {n})")
        if need:
            causes.append(f"{sum(need.values())} dòng hành vi chưa sang '{dst}'. Nếu sync.py là BẢN CŨ (nhận diện theo "
                          "(người dùng, sản phẩm, hành vi) không có thời điểm) thì các dòng lặp lại như 'thêm giỏ' / 'mua' nhiều lần "
                          "sẽ KHÔNG BAO GIỜ được sao chép: hãy dùng sync.py bản mới")

        # ---- 3) Nhật ký kho
        def mcount(alias):
            c = Counter()
            for p, ch, rs, cr, un in StockMovement.objects.using(alias).values_list(
                    "product_id", "change", "reason", "created_at", "created_by__username"):
                c[(pk[alias].get(p), cr, rs, ch, un or "")] += 1
            return c
        ms, md = mcount(src), mcount(dst)
        miss = Counter()
        for k, n in ms.items():
            if n > md.get(k, 0):
                miss[k] = n - md.get(k, 0)
        P(f"\n[Nhật ký kho] '{src}': {sum(ms.values())} dòng | '{dst}': {sum(md.values())} dòng | "
          f"'{dst}' còn thiếu: {sum(miss.values())}")
        for k, n in list(miss.items())[:lim]:
            P(f"   - {k[0]} | {k[2]} | {k[3]:+d} | {k[1]:%d/%m %H:%M:%S} | {k[4] or '(thiết bị)'}  (thiếu {n})")
        if miss:
            in_dup = [k for k in miss if any(k[0] == dk for dk in dup[src])]
            causes.append(f"{sum(miss.values())} dòng nhật ký kho chưa sang '{dst}'"
                          + (f" ({len(in_dup)} dòng thuộc sản phẩm trùng khóa)" if in_dup else "")
                          + ": chạy sync_data (đẩy lên); nếu vẫn thiếu, gửi mẫu dòng ở trên để kiểm tra")

        P("\n" + "=" * 78)
        if causes:
            P("NGUYÊN NHÂN KHẢ DĨ / VIỆC CẦN LÀM:")
            P("\n".join(f" {i}. {c}" for i, c in enumerate(causes, 1)))
        else:
            P("Không thấy chênh lệch nào do đồng bộ: hai CSDL khớp theo cách nhận diện của sync.py.")
        text = "\n".join(out)
        self.stdout.write(text)
        if opts.get("report"):
            Path(opts["report"]).write_text(text, encoding="utf-8")
            self.stdout.write(f"\nĐã lưu báo cáo: {opts['report']}")