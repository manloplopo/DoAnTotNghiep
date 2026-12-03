# Sports Recommender — Khung dự án Django

Đây là khung dự án Django ban đầu cho đồ án "Ứng dụng Hybrid Filtering trong
hệ thống gợi ý sản phẩm thể thao", gồm 2 bảng dữ liệu cốt lõi (`Product`,
`UserInteraction`) và dữ liệu sản phẩm mẫu để bắt đầu ngay.

## 1. Mở dự án bằng VS Code

1. Giải nén file zip, mở thư mục `sports_recommender` bằng VS Code
   (File → Open Folder...).
2. Cài extension **Python** của Microsoft nếu chưa có (mục Extensions bên trái).

## 2. Cài đặt môi trường (mở Terminal trong VS Code: Ctrl + `)

```bash
# Tạo môi trường ảo
python -m venv venv

# Kích hoạt môi trường ảo
# Windows:
venv\Scripts\activate
# macOS/Linux:
source venv/bin/activate

# Cài thư viện
pip install -r requirements.txt
```

Sau khi kích hoạt venv, chọn đúng Python interpreter trong VS Code:
Ctrl+Shift+P → "Python: Select Interpreter" → chọn interpreter nằm trong
thư mục `venv`.

## 3. Khởi tạo database

```bash
python manage.py migrate
```

## 4. Nạp dữ liệu sản phẩm mẫu (12 sản phẩm thể thao có sẵn)

```bash
python manage.py import_products
```

Muốn dùng file CSV khác, đặt file vào thư mục `data/` rồi chạy:

```bash
python manage.py import_products --file data/ten_file_cua_ban.csv
```

## 5. Tạo tài khoản quản trị để xem dữ liệu qua giao diện Admin

```bash
python manage.py createsuperuser
```
(nhập username/email/password theo hướng dẫn trên màn hình)

## 6. Chạy server

```bash
python manage.py runserver
```

Mở trình duyệt vào:
- http://127.0.0.1:8000/admin/ — trang quản trị, đăng nhập bằng tài khoản vừa
  tạo, vào mục "Sản phẩm" để xem 12 sản phẩm mẫu, hoặc thêm/sửa dữ liệu.

## Cấu trúc thư mục

```
sports_recommender/
├── config/              # Cấu hình Django project (settings, urls)
├── products/            # App chính
│   ├── models.py        # Model Product và UserInteraction
│   ├── admin.py         # Đăng ký model vào trang quản trị
│   └── management/
│       └── commands/
│           └── import_products.py   # Lệnh nạp CSV vào DB
├── data/
│   └── products_sample.csv   # 12 sản phẩm thể thao mẫu
├── manage.py
└── requirements.txt
```

## Bước tiếp theo (theo lộ trình đồ án)

1. Thêm dữ liệu `UserInteraction` giả lập (script random hóa hành vi người
   dùng) để có đủ dữ liệu huấn luyện mô hình CF.
2. Xây dựng trang danh sách/chi tiết sản phẩm (views + templates).
3. Bắt đầu cài đặt mô hình Content-based Filtering (mục 2.3 trong đề cương).

# Cập nhật thanh toán chuyển khoản + xác nhận đơn hàng

Sao chép các file vào đúng thư mục trong dự án (cấu trúc zip khớp với thư mục `products/`).
Nếu template của bạn không nằm ở `products/templates/products/` thì chép vào chỗ đang chứa `checkout.html`.

1. Chép đè: `products/models.py`, `products/views.py`, `products/urls.py` và 4 file template.
2. Thêm mới: `products/payments.py`, `products/management/...`.
3. Dán nội dung `SETTINGS_ADDITIONS.txt` vào `config/settings.py`.
4. Chạy:
   python manage.py makemigrations products
   python manage.py migrate
5. Đơn cũ: đánh dấu đơn đã hoàn thành là đã thanh toán:
   python manage.py shell -c "from products.models import Order; Order.objects.filter(status='completed').update(payment_status='paid')"
6. Hủy đơn quá hạn (chạy tay hoặc đặt lịch): python manage.py cancel_expired_orders
