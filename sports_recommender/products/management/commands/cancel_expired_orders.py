"""Tự hủy đơn chuyển khoản quá hạn chưa thanh toán và hoàn lại tồn kho.

Chạy tay:        python manage.py cancel_expired_orders
Chạy định kỳ:    Task Scheduler (Windows) hoặc cron, ví dụ mỗi 15 phút.
"""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from products import payments
from products.models import Order


class Command(BaseCommand):
    help = "Hủy đơn chuyển khoản quá hạn chưa thanh toán (hoàn lại tồn kho)."

    def handle(self, *args, **options):
        from products.views import _cancel_order_and_restore

        cutoff = timezone.now() - timedelta(hours=payments.hold_hours())
        ids = list(Order.objects.filter(
            status="pending", payment_method="bank", payment_status="unpaid",
            created_at__lt=cutoff).values_list("id", flat=True))

        done = 0
        for oid in ids:
            with transaction.atomic():
                order = Order.objects.select_for_update().get(id=oid)
                if order.status != "pending" or order.payment_status != "unpaid":
                    continue   # vừa được thanh toán / xử lý trong lúc chạy
                _cancel_order_and_restore(order, None)
                done += 1
        self.stdout.write(self.style.SUCCESS(f"Đã hủy {done} đơn quá hạn."))
