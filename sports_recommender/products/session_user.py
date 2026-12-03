"""
Xác định người dùng hiện tại:
1. Tài khoản đã đăng nhập thật (hỗ trợ nhiều thiết bị cùng tài khoản).
2. Chỉ khi DEBUG: user demo chọn từ bộ chuyển đổi trên header.
3. Còn lại: None (khách vãng lai, không ghi nhận hành vi).
"""

from django.conf import settings
from django.contrib.auth.models import User


def get_session_user(request):
    if request.user.is_authenticated:
        return request.user

    if settings.DEBUG:
        demo_username = request.session.get("demo_username")
        if demo_username and demo_username != "guest_user":
            user, _ = User.objects.get_or_create(username=demo_username)
            return user

    return None