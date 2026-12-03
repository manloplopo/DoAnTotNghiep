from django.shortcuts import render, redirect
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import User
from django.utils.http import url_has_allowed_host_and_scheme
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

def register_view(request):
    if request.user.is_authenticated:
        return redirect("products:product_list")

    errors = []
    form = {"username": "", "email": ""}
    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        email = request.POST.get("email", "").strip().lower()
        pwd1 = request.POST.get("password1", "")
        pwd2 = request.POST.get("password2", "")
        form = {"username": username, "email": email}

        if not username or not email or not pwd1:
            errors.append("Vui lòng nhập đầy đủ tên đăng nhập, email và mật khẩu.")
        else:
            try:
                validate_email(email)
            except ValidationError:
                errors.append("Email không hợp lệ.")
            if User.objects.filter(username__iexact=username).exists():
                errors.append("Tên đăng nhập này đã tồn tại.")
            if User.objects.filter(email__iexact=email).exists():
                errors.append("Email này đã được sử dụng.")
            if pwd1 != pwd2:
                errors.append("Mật khẩu nhập lại không khớp.")
            else:
                try:
                    validate_password(pwd1, user=User(username=username, email=email))
                except ValidationError as exc:
                    errors.extend(exc.messages)

        if not errors:
            user = User.objects.create_user(username=username, email=email, password=pwd1)
            login(request, user)
            return redirect("products:product_list")

    return render(request, "products/register.html", {"errors": errors, "form": form})


def login_view(request):
    if request.user.is_authenticated:
        next_url = request.GET.get("next", "")
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
            return redirect(next_url)
        return redirect("products:product_list")

    error = None
    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "").strip()

        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            return redirect("products:product_list")
        else:
            error = "Sai tên đăng nhập hoặc mật khẩu."

    return render(request, "products/login.html", {"error": error})


def logout_view(request):
    logout(request)
    return redirect("products:product_list")