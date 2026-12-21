import time
from decimal import Decimal
from products.models import Product

l = Product.objects.using('local').exclude(sku__isnull=True).exclude(sku='').order_by('id').first()
o = Product.objects.using('online').get(sku=l.sku)
print("SKU:", l.sku, "-", l.name)
print("TRUOC  | local:", l.price, l.updated_at, "| online:", o.price, o.updated_at)

l.price = Decimal('111000'); l.save()          # sửa bên cục bộ trước (cũ hơn)
time.sleep(3)
o.price = Decimal('222000'); o.save()          # sửa bên trực tuyến sau (mới hơn)

l.refresh_from_db(); o.refresh_from_db()
print("SAU SUA| local:", l.price, l.updated_at, "| online:", o.price, o.updated_at)