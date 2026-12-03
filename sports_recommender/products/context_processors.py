# products/context_processors.py  (DỰNG LẠI hàm user_role đã bị ghi đè)
# Cấp cho mọi template: is_staff_role, is_admin_role, show_demo_switcher.
from django.conf import settings

from .models import UserProfile
from .session_user import get_session_user


def user_role(request):
    user = get_session_user(request)
    role = "customer"
    if user:
        profile = UserProfile.objects.filter(user=user).only("role").first()
        if profile:
            role = profile.role
        elif user.is_superuser:
            role = "admin"
    return {
        "is_staff_role": role in ("staff", "admin"),
        "is_admin_role": role == "admin",
        "show_demo_switcher": settings.DEBUG,
    }