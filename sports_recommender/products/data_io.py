"""Nhập/xuất dữ liệu: đọc CSV/Excel, kiểm tra từng dòng, ghi báo cáo CSV/Excel."""

import csv
import datetime
import io
import re
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.db.models import Count, DecimalField, ExpressionWrapper, F, Sum
from django.db.models.functions import TruncDate
from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from .models import Order, OrderDetail, Product, StockMovement

MAX_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_ROWS = 2000

IMPORT_COLUMNS = [
    "sku", "name", "sport", "brand", "price", "stock",
    "description", "image_url", "available_sizes", "low_stock_threshold","category",
]
REQUIRED_COLUMNS = ["name", "sport", "price", "stock"]

COLUMN_HELP = [
    ("sku", "Không bắt buộc", "Mã SKU/QR duy nhất. Có SKU: cập nhật sản phẩm cùng SKU, chưa có thì tạo mới. Không có SKU: khớp theo tên + thương hiệu."),
    ("name", "Bắt buộc", "Tên sản phẩm (tối đa 255 ký tự)."),
    ("sport", "Bắt buộc", "cau_long, tennis, bong_da, chay_bo, gym, khac (hoặc tên tiếng Việt như Cầu lông)."),
    ("brand", "Không bắt buộc", "Thương hiệu. Để trống khi cập nhật thì giữ nguyên giá trị cũ."),
    ("price", "Bắt buộc", "Giá bán (VNĐ), số nguyên dương."),
    ("stock", "Bắt buộc", "Tồn kho, số nguyên không âm."),
    ("description", "Không bắt buộc", "Mô tả. Để trống khi cập nhật thì giữ nguyên."),
    ("image_url", "Không bắt buộc", "Đường dẫn ảnh, bắt đầu bằng http:// hoặc https://"),
    ("available_sizes", "Không bắt buộc", "Các size cách nhau bằng dấu phẩy, ví dụ S,M,L"),
    ("low_stock_threshold", "Không bắt buộc", "Ngưỡng cảnh báo tồn thấp, số nguyên không âm (mặc định 5)."),
    ("category", "Không bắt buộc", "Tên danh mục đã có trong hệ thống (Giày, Quần áo, Dụng cụ, Phụ kiện). Để trống khi cập nhật thì giữ nguyên."),
]
EXAMPLE_ROW = [
    "SP-0001", "Vợt cầu lông Yonex Astrox", "cau_long", "Yonex", 2500000, 20,
    "Vợt tấn công cân bằng", "", "", 5, "Dụng cụ",
]

SPORT_KEYS = {key for key, _label in Product.SPORT_CHOICES}
SPORT_BY_LABEL = {label.lower(): key for key, label in Product.SPORT_CHOICES}
URL_VALIDATOR = URLValidator(schemes=["http", "https"])


class ImportFileError(Exception):
    """File tải lên không đọc được hoặc sai cấu trúc."""


# ============================== NHẬP FILE ==============================

def _text(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _to_int(value, label, minimum, maximum):
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValueError(f"Thiếu {label}.")
    if isinstance(value, bool):
        raise ValueError(f"{label} không hợp lệ.")
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value))
    else:
        s = str(value).strip().lower().replace("vnđ", "").replace("đ", "").replace(" ", "")
        if re.fullmatch(r"\d{1,3}([.,]\d{3})+", s):
            s = re.sub(r"[.,]", "", s)
        try:
            number = Decimal(s)
        except InvalidOperation:
            raise ValueError(f"{label} phải là số.")
    if not number.is_finite():
        raise ValueError(f"{label} không hợp lệ.")
    if number != number.to_integral_value():
        raise ValueError(f"{label} phải là số nguyên.")
    number = int(number)
    if number < minimum:
        raise ValueError(f"{label} phải từ {minimum} trở lên.")
    if number > maximum:
        raise ValueError(f"{label} quá lớn.")
    return number


def read_table(uploaded):
    """Đọc file CSV/XLSX, trả về list[(số dòng trong file, dict cột->giá trị)]."""
    name = (uploaded.name or "").lower()
    if uploaded.size > MAX_UPLOAD_BYTES:
        raise ImportFileError("File quá lớn (tối đa 2 MB).")

    if name.endswith(".csv"):
        try:
            text = uploaded.read().decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ImportFileError(
                "File CSV phải lưu với mã hóa UTF-8 (trong Excel chọn Save As > CSV UTF-8).")
        first_line = text.splitlines()[0] if text.strip() else ""
        delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
        table = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    elif name.endswith(".xlsx"):
        try:
            workbook = load_workbook(io.BytesIO(uploaded.read()), read_only=True, data_only=True)
            table = [list(row) for row in workbook.worksheets[0].iter_rows(values_only=True)]
            workbook.close()
        except Exception:
            raise ImportFileError("Không đọc được file Excel (.xlsx).")
    else:
        raise ImportFileError("Chỉ hỗ trợ file .csv hoặc .xlsx.")

    if not table:
        raise ImportFileError("File rỗng.")
    header = [_text(c).lower() for c in table[0]]
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise ImportFileError("Thiếu cột bắt buộc: " + ", ".join(missing) + ". Hãy dùng file mẫu.")

    data_rows = table[1:]
    if len(data_rows) > MAX_ROWS:
        raise ImportFileError(f"File có quá nhiều dòng (tối đa {MAX_ROWS}).")

    rows = []
    for line_no, values in enumerate(data_rows, start=2):  # dòng 1 là tiêu đề
        record = {col: val for col, val in zip(header, values) if col}
        if all(_text(v) == "" for v in record.values()):
            continue
        rows.append((line_no, record))
    return rows


def validate_row(record, seen_skus, row_no,category_map=None):
    """Kiểm tra 1 dòng. Trả về (dữ liệu đã chuẩn hóa, danh sách lỗi)."""
    errors = []
    data = {}

    name = _text(record.get("name"))
    if not name:
        errors.append("Thiếu tên sản phẩm.")
    elif len(name) > 255:
        errors.append("Tên sản phẩm dài quá 255 ký tự.")
    data["name"] = name

    key = _text(record.get("sport")).lower()
    sport = key if key in SPORT_KEYS else SPORT_BY_LABEL.get(key)
    if not sport:
        errors.append("Môn thể thao không hợp lệ (dùng: " + ", ".join(sorted(SPORT_KEYS)) + ").")
    data["sport"] = sport

    for field, label, minimum, maximum in (
        ("price", "Giá", 1, 10**12 - 1),
        ("stock", "Tồn kho", 0, 10**9),
    ):
        try:
            data[field] = _to_int(record.get(field), label, minimum, maximum)
        except ValueError as exc:
            errors.append(str(exc))

    threshold_raw = record.get("low_stock_threshold")
    if _text(threshold_raw) == "":
        data["low_stock_threshold"] = None
    else:
        try:
            data["low_stock_threshold"] = _to_int(threshold_raw, "Ngưỡng cảnh báo", 0, 10**6)
        except ValueError as exc:
            errors.append(str(exc))

    brand = _text(record.get("brand"))
    if len(brand) > 100:
        errors.append("Thương hiệu dài quá 100 ký tự.")
    data["brand"] = brand
    data["description"] = _text(record.get("description"))

    image_url = _text(record.get("image_url"))
    if image_url:
        if len(image_url) > 200:
            errors.append("Đường dẫn ảnh dài quá 200 ký tự.")
        else:
            try:
                URL_VALIDATOR(image_url)
            except ValidationError:
                errors.append("Đường dẫn ảnh không hợp lệ (phải bắt đầu bằng http:// hoặc https://).")
    data["image_url"] = image_url

    parts = [p.strip() for p in re.split(r"[,;]", _text(record.get("available_sizes"))) if p.strip()]
    if any(len(p) > 20 for p in parts):
        errors.append("Mỗi size tối đa 20 ký tự.")
    sizes = ",".join(parts)
    if len(sizes) > 200:
        errors.append("Danh sách size dài quá 200 ký tự.")
    data["available_sizes"] = sizes

    sku = _text(record.get("sku"))
    if len(sku) > 50:
        errors.append("Mã SKU dài quá 50 ký tự.")
    if sku:
        if sku.lower() in seen_skus:
            errors.append(f"Mã SKU trùng với dòng {seen_skus[sku.lower()]} trong cùng file.")
        else:
            seen_skus[sku.lower()] = row_no
    data["sku"] = sku


    cat_raw = _text(record.get("category"))
    category = None
    if cat_raw:
        category = (category_map or {}).get(cat_raw.lower())
        if category is None:
            errors.append(f"Danh mục '{cat_raw}' chưa tồn tại (tạo trong trang quản trị hoặc để trống).")
    data["category"] = category

    return data, errors


def apply_import(valid_rows, filename, actor):
    """Ghi các dòng hợp lệ trong MỘT giao dịch. Trả về (số tạo mới, số cập nhật)."""
    created = updated = 0
    note = f"Nhập từ file {filename}"[:255]
    with transaction.atomic():
        for _row_no, data in valid_rows:
            if data["sku"]:
                product = Product.objects.select_for_update().filter(
                    sku__iexact=data["sku"]).first()
            else:
                product = Product.objects.select_for_update().filter(
                    name__iexact=data["name"], brand__iexact=data["brand"]).first()

            core = {
                "name": data["name"], "sport": data["sport"],
                "price": data["price"], "stock": data["stock"],
            }
            optional = {
                k: data[k] for k in ("brand", "description", "image_url", "available_sizes")
                if data[k]
            }
            if data["low_stock_threshold"] is not None:
                optional["low_stock_threshold"] = data["low_stock_threshold"]

            if data.get("category") is not None:
                optional["category"] = data["category"]

            if product is None:
                product = Product(**core, **optional)
                if data["sku"]:
                    product.sku = data["sku"]
                product.save()
                if product.stock > 0:
                    StockMovement.objects.create(
                        product=product, change=product.stock, reason="import",
                        note=note, created_by=actor)
                created += 1
            else:
                old_stock = product.stock
                for field, value in {**core, **optional}.items():
                    setattr(product, field, value)
                product.save()
                if product.stock != old_stock:
                    StockMovement.objects.create(
                        product=product, change=product.stock - old_stock,
                        reason="import", note=note, created_by=actor)
                updated += 1
    return created, updated


# ============================== XUẤT FILE ==============================

def _csv_safe(value):
    """Chống chèn công thức khi mở CSV bằng Excel."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def build_response(filename_base, sheets, fmt):
    """sheets: list[(tên sheet, tiêu đề, các dòng)]. CSV chỉ xuất sheet đầu tiên."""
    stamp = timezone.localtime().strftime("%Y%m%d_%H%M")

    if fmt == "csv":
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename_base}_{stamp}.csv"'
        response.write("\ufeff")  # BOM để Excel hiển thị đúng tiếng Việt
        writer = csv.writer(response)
        _title, header, rows = sheets[0]
        writer.writerow(header)
        for row in rows:
            writer.writerow([_csv_safe(v) for v in row])
        return response

    workbook = Workbook()
    for index, (title, header, rows) in enumerate(sheets):
        ws = workbook.active if index == 0 else workbook.create_sheet()
        ws.title = title[:31]
        ws.append(list(header))
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for row in rows:
            ws.append(list(row))

        widths = [len(str(h)) for h in header]
        for row in ws.iter_rows(min_row=2):
            for i, cell in enumerate(row):
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    cell.data_type = "s"  # luôn là văn bản, không chạy như công thức
                if i < len(widths):
                    widths[i] = max(widths[i], min(len(str(cell.value or "")), 50))
        for i, width in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(i)].width = width + 2
        ws.freeze_panes = "A2"

    buffer = io.BytesIO()
    workbook.save(buffer)
    response = HttpResponse(
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="{filename_base}_{stamp}.xlsx"'
    return response


def parse_date(value):
    try:
        return datetime.date.fromisoformat(value) if value else None
    except ValueError:
        return None


def template_sheets():
    return [
        ("Mẫu", IMPORT_COLUMNS, [EXAMPLE_ROW]),
        ("Hướng dẫn", ["Cột", "Yêu cầu", "Mô tả"], COLUMN_HELP),
    ]


def products_sheet():
    """Danh sách sản phẩm đúng định dạng file nhập (sửa rồi nhập lại được)."""
    rows = [
        [p.sku or "", p.name, p.sport, p.brand, int(p.price), p.stock,
         p.description, p.image_url, p.available_sizes, p.low_stock_threshold,
         p.category.name if p.category else ""]
        for p in Product.objects.select_related("category").order_by("id")
    ]
    return [("Sản phẩm", IMPORT_COLUMNS, rows)]


def orders_sheet(date_from=None, date_to=None, status=""):
    qs = Order.objects.select_related("user").prefetch_related("items__product")
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)
    if status in dict(Order.STATUS_CHOICES):
        qs = qs.filter(status=status)

        header = ["Mã đơn", "Ngày đặt", "Tài khoản", "Người nhận", "Số điện thoại", "Địa chỉ",
              "Thanh toán", "Trạng thái thanh toán", "Trạng thái", "Tổng tiền (VNĐ)", "Chi tiết sản phẩm"]
    rows = []
    for o in qs.order_by("-created_at"):
        detail = "; ".join(
            f"{i.product.name}{' (' + i.size + ')' if i.size else ''} x{i.quantity}"
            for i in o.items.all())
        rows.append([
            o.id, timezone.localtime(o.created_at).strftime("%d/%m/%Y %H:%M"),
            o.user.username, o.customer_name, o.phone, o.shipping_address,
            o.get_payment_method_display(), o.get_payment_status_display(), o.get_status_display(),
            int(o.total_amount), detail,
        ])
    return [("Đơn hàng", header, rows)]


def revenue_sheets(date_from=None, date_to=None):
    """Doanh thu chỉ tính các đơn đã hoàn thành."""
    orders = Order.objects.filter(status="completed")
    details = OrderDetail.objects.filter(order__status="completed")
    if date_from:
        orders = orders.filter(created_at__date__gte=date_from)
        details = details.filter(order__created_at__date__gte=date_from)
    if date_to:
        orders = orders.filter(created_at__date__lte=date_to)
        details = details.filter(order__created_at__date__lte=date_to)

    by_day = (
        orders.annotate(day=TruncDate("created_at")).values("day")
        .annotate(n=Count("id"), total=Sum("total_amount")).order_by("day")
    )
    day_rows = [[r["day"].strftime("%d/%m/%Y"), r["n"], int(r["total"] or 0)] for r in by_day]
    total_orders = sum(r[1] for r in day_rows)
    total_revenue = sum(r[2] for r in day_rows)
    day_rows.append(["Tổng cộng", total_orders, total_revenue])

    line_total = ExpressionWrapper(
        F("price") * F("quantity"),
        output_field=DecimalField(max_digits=16, decimal_places=0))
    by_product = (
        details.values("product__name")
        .annotate(qty=Sum("quantity"), revenue=Sum(line_total)).order_by("-revenue")
    )
    product_rows = [
        [r["product__name"], r["qty"], int(r["revenue"] or 0)] for r in by_product
    ]

    return [
        ("Theo ngày", ["Ngày", "Số đơn", "Doanh thu (VNĐ)"], day_rows),
        ("Theo sản phẩm", ["Sản phẩm", "Số lượng bán", "Doanh thu (VNĐ)"], product_rows),
    ]


def stock_sheet(low_only=False):
    header = ["Mã SKU", "Tên sản phẩm", "Môn thể thao", "Thương hiệu", "Giá (VNĐ)",
              "Tồn kho", "Ngưỡng cảnh báo", "Tình trạng", "Các size", "Cập nhật lần cuối"]
    rows = []
    for p in Product.objects.order_by("sport", "name"):
        if low_only and not p.is_low_stock:
            continue
        if p.stock <= 0:
            state = "Hết hàng"
        elif p.is_low_stock:
            state = "Tồn thấp"
        else:
            state = "Còn hàng"
        rows.append([
            p.sku or "", p.name, p.get_sport_display(), p.brand, int(p.price),
            p.stock, p.low_stock_threshold, state, p.available_sizes,
            timezone.localtime(p.updated_at).strftime("%d/%m/%Y %H:%M"),
        ])
    return [("Tồn kho", header, rows)]