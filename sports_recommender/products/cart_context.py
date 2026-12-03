# products/cart_context.py  (FILE MỚI, không đụng context_processors.py cũ)
# Cấp biến `cart_count` cho header (số lượng trong "Giỏ hàng (n)").
# Đăng ký trong settings.py -> TEMPLATES[0]["OPTIONS"]["context_processors"]:
#     "products.cart_context.cart_count",
from django.db.models import Sum

from .models import CartItem
from .session_user import get_session_user


def cart_count(request):
    user = get_session_user(request)
    if not user:
        return {"cart_count": 0}
    total = CartItem.objects.filter(user=user).aggregate(n=Sum("quantity"))["n"]
    return {"cart_count": total or 0}