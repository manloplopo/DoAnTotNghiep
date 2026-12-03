from functools import wraps
from urllib.parse import quote, urlparse

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse

from .session_user import get_session_user


def get_role(user):
    """Trả về 'admin', 'staff', 'customer' hoặc None (chưa đăng nhập)."""
    if not user.is_authenticated:
        return None
    if user.is_superuser:
        return "admin"
    profile = getattr(user, "profile", None)
    return profile.role if profile else "customer"


def login_required_session(view_func):
    """Bắt buộc có người dùng (đăng nhập thật, hoặc demo khi DEBUG).
    - Request AJAX: trả JSON 401 để JS tự chuyển sang trang đăng nhập.
    - Request thường: chuyển sang trang đăng nhập, quay lại trang cũ sau khi xong.
    """
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if get_session_user(request) is None:
            login_url = reverse("products:login")
            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                return JsonResponse(
                    {"status": "login_required", "login_url": login_url}, status=401
                )
            if request.method == "GET":
                next_url = request.get_full_path()
            else:
                next_url = urlparse(request.META.get("HTTP_REFERER", "")).path or "/"
            return redirect(f"{login_url}?next={next_url}")
        return view_func(request, *args, **kwargs)
    return wrapper


def role_required(*roles):
    """Chỉ cho phép tài khoản ĐĂNG NHẬP THẬT có vai trò nằm trong `roles`."""
    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                login_url = reverse("products:login")
                if request.method == "GET":
                    return redirect(f"{login_url}?next={quote(request.get_full_path())}")
                return redirect(login_url)
            if get_role(request.user) not in roles:
                messages.error(request, "Bạn không có quyền truy cập chức năng này.")
                return redirect("products:product_list")
            return view_func(request, *args, **kwargs)
        return wrapper
    return decorator