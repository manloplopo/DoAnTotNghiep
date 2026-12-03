import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from products.management.commands.backup_data import write_log
from products.models import Order, OrderDetail, Product, StockMovement


def floor_ms(dt):
    """Cắt thời gian về mili giây, giống cách file sao lưu cũ đã làm."""
    return dt.replace(microsecond=dt.microsecond // 1000 * 1000)


def is_truncated(dt):
    return dt.microsecond % 1000 == 0


class Command(BaseCommand):
    help = ("Sửa dữ liệu bị nhân đôi do khôi phục từ file sao lưu cũ (thời gian bị cắt về mili giây): "
            "xóa bản ghi trùng của Nhật ký kho và Đơn hàng, đặt lại tồn kho theo file sao lưu đúng. "
            "Mặc định chỉ CHẠY THỬ; thêm --apply để ghi thật.")

    def add_arguments(self, parser):
        parser.add_argument("--backup-file", required=True,
                            help="File sao lưu ĐÚNG (trước sự cố) dùng làm chuẩn cho tồn kho")
        parser.add_argument("--databases", nargs="+", default=["local", "online"],
                            help="Các CSDL cần sửa (mặc định: local online)")
        parser.add_argument("--apply", action="store_true", help="Ghi thật vào CSDL")
        parser.add_argument("--yes", action="store_true", help="Bỏ qua bước hỏi xác nhận")

    # ---- tìm bản ghi trùng ----
    def _groups(self, rows, key_fn):
        groups = {}
        for r in rows:
            groups.setdefault(key_fn(r) + (floor_ms(r.created_at),), []).append(r)
        return [g for g in groups.values() if len(g) > 1]

    def _plan(self, db):
        movs = list(StockMovement.objects.using(db).order_by("pk"))
        orders = list(Order.objects.using(db).order_by("pk"))
        detail_count = {o.pk: OrderDetail.objects.using(db).filter(order_id=o.pk).count() for o in orders}

        del_movs, mov_groups = [], 0
        for g in self._groups(movs, lambda m: (m.product_id, m.change, m.reason, m.note)):
            mov_groups += 1
            g.sort(key=lambda m: (is_truncated(m.created_at), m.pk))   # giữ bản có micro giây đầy đủ
            del_movs += g[1:]

        del_orders, order_groups, warnings = [], 0, []
        for g in self._groups(orders, lambda o: (o.user_id, o.customer_name, o.phone, o.total_amount)):
            order_groups += 1
            g.sort(key=lambda o: (-detail_count[o.pk], is_truncated(o.created_at), o.pk))  # ưu tiên bản còn chi tiết đơn
            keeper = g[0]
            if is_truncated(keeper.created_at) and any(not is_truncated(o.created_at) for o in g[1:]):
                warnings.append(f"Đơn #{keeper.pk}: bản giữ lại có thời gian bị cắt (do bản đầy đủ không còn chi tiết đơn)")
            del_orders += g[1:]
        return movs, orders, del_movs, mov_groups, del_orders, order_groups, detail_count, warnings

    def handle(self, *args, **options):
        for db in options["databases"]:
            if db not in settings.DATABASES:
                raise CommandError(f"Chưa khai báo CSDL '{db}' trong settings.py")
        try:
            with open(options["backup_file"], "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception as exc:
            raise CommandError(f"Không đọc được file sao lưu: {exc}") from exc
        good_stock = {r["fields"]["sku"]: r["fields"]["stock"]
                      for r in data if r["model"] == "products.product" and r["fields"].get("sku")}
        if not good_stock:
            raise CommandError("File sao lưu không có sản phẩm nào (có SKU)")

        apply_ = options["apply"]
        plans = {}
        for db in options["databases"]:
            movs, orders, del_movs, mg, del_orders, og, dcount, warnings = self._plan(db)
            stock_fix = []
            for p in Product.objects.using(db).exclude(sku__isnull=True):
                if p.sku in good_stock and p.stock != good_stock[p.sku]:
                    stock_fix.append((p, good_stock[p.sku]))
            plans[db] = (del_movs, del_orders, stock_fix)

            self.stdout.write(self.style.MIGRATE_HEADING(
                f"\n=== CSDL '{db}'{'' if apply_ else '  [CHẠY THỬ, KHÔNG GHI]'} ==="))
            self.stdout.write(f"Nhật ký kho : hiện có {len(movs):>4} | nhóm trùng {mg:>4} | sẽ xóa {len(del_movs):>4}")
            self.stdout.write(f"Đơn hàng    : hiện có {len(orders):>4} | nhóm trùng {og:>4} | sẽ xóa {len(del_orders):>4}"
                              f" (kèm {sum(dcount[o.pk] for o in del_orders)} chi tiết đơn)")
            self.stdout.write(f"Tồn kho     : {len(stock_fix)} sản phẩm sẽ đặt lại theo file sao lưu")
            for p, target in stock_fix:
                self.stdout.write(f"    {p.sku:<14}{p.stock:>6} -> {target}")
            for w in warnings:
                self.stdout.write(self.style.WARNING(f"Cảnh báo: {w}"))

        if not apply_:
            self.stdout.write(self.style.SUCCESS("\nChạy thử xong, chưa ghi gì. Thêm --apply để sửa thật."))
            return

        if not options["yes"]:
            self.stdout.write(self.style.WARNING("\nCẢNH BÁO: các bản ghi trùng nói trên sẽ bị XÓA vĩnh viễn."))
            if input("Gõ 'yes' để tiếp tục: ").strip().lower() != "yes":
                self.stdout.write("Đã hủy, không có gì thay đổi.")
                return

        for db, (del_movs, del_orders, stock_fix) in plans.items():
            try:
                with transaction.atomic(using=db):
                    StockMovement.objects.using(db).filter(pk__in=[m.pk for m in del_movs]).delete()
                    Order.objects.using(db).filter(pk__in=[o.pk for o in del_orders]).delete()
                    for p, target in stock_fix:
                        # update() không đổi updated_at nên không gây "bản mới hơn" ở lần đồng bộ sau
                        Product.objects.using(db).filter(pk=p.pk).update(stock=target)
            except Exception as exc:
                detail = (str(exc).splitlines() or ["không rõ"])[0][:200]
                write_log(f"LỖI | sửa trùng lặp {db} | đã hoàn tác: {detail}")
                raise CommandError(f"Sửa thất bại ở '{db}', đã hoàn tác: {detail}") from exc
            write_log(f"OK | sửa trùng lặp {db} | xóa {len(del_movs)} nhật ký kho, {len(del_orders)} đơn hàng, "
                      f"đặt lại tồn kho {len(stock_fix)} sản phẩm")
            self.stdout.write(self.style.SUCCESS(
                f"Đã sửa '{db}': xóa {len(del_movs)} nhật ký kho, {len(del_orders)} đơn hàng, "
                f"đặt lại tồn kho {len(stock_fix)} sản phẩm."))