import json
import threading
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.test import Client, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse

from products.models import CartItem, Order, OrderDetail, Product, StockMovement, UserProfile

AJAX = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}

PWD = "Pass12345!x"


def make_user(name, role="customer"):
    u = User.objects.create_user(name, password=PWD)
    UserProfile.objects.update_or_create(user=u, defaults={"role": role})
    return u


class PhanQuyenTests(TestCase):
    def setUp(self):
        self.p = Product.objects.create(name="Giay test", sport="khac", price=Decimal("100000"), stock=5)

    def test_khach_vang_lai_bi_chuyen_sang_dang_nhap(self):
        r = self.client.post(reverse("products:add_to_cart", args=[self.p.id]))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login/", r["Location"])

    def test_khach_hang_khong_vao_duoc_trang_quan_ly(self):
        make_user("kh1")
        self.client.login(username="kh1", password=PWD)
        r = self.client.get(reverse("products:staff_orders"))
        self.assertEqual(r.status_code, 302)

    def test_nhan_vien_vao_duoc_trang_quan_ly(self):
        make_user("nv1", role="staff")
        self.client.login(username="nv1", password=PWD)
        r = self.client.get(reverse("products:staff_orders"))
        self.assertEqual(r.status_code, 200)


class GioHangTests(TestCase):
    def test_them_gio_chi_cong_1(self):
        p = Product.objects.create(name="Vot", sport="cau_long", price=Decimal("200000"), stock=5)
        make_user("kh2")
        self.client.login(username="kh2", password=PWD)
        self.client.post(reverse("products:add_to_cart", args=[p.id]), {"size": ""})
        self.assertEqual(CartItem.objects.get(product=p).quantity, 1)

    def test_them_san_pham_cuoi_cung_khong_loi_500(self):
        p = Product.objects.create(name="Vot 2", sport="cau_long", price=Decimal("200000"), stock=1)
        make_user("kh3")
        self.client.login(username="kh3", password=PWD)
        r = self.client.post(reverse("products:add_to_cart", args=[p.id]), {"size": ""})
        self.assertEqual(r.status_code, 302)


@skipUnlessDBFeature("has_select_for_update")   # bỏ qua trên SQLite
class DatHangDongThoiTests(TransactionTestCase):
    N = 10

    def setUp(self):
        self.p = Product.objects.create(name="LOADTEST", sport="khac", price=Decimal("100000"), stock=1)
        for i in range(self.N):
            u = make_user(f"lt{i}")
            CartItem.objects.create(user=u, product=self.p, size="", quantity=1)

    def test_10_nguoi_mua_san_pham_cuoi_cung(self):
        barrier = threading.Barrier(self.N)
        errors = []

        def worker(i):
            try:
                c = Client()
                c.login(username=f"lt{i}", password=PWD)
                barrier.wait(timeout=60)
                c.post(reverse("products:checkout"), {
                    "customer_name": f"Nguoi {i}", "phone": "0912345678",
                    "shipping_address": "123 Nguyen Hue, Quan 1, TPHCM",
                    "payment_method": "cod",
                })
            except Exception as exc:
                errors.append(repr(exc))
            finally:
                connections.close_all()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(self.N)]
        [t.start() for t in threads]
        [t.join() for t in threads]

        self.p.refresh_from_db()
        self.assertEqual(errors, [])
        self.assertEqual(Order.objects.count(), 1)          # chỉ 1 người mua được
        self.assertEqual(self.p.stock, 0)                   # tồn kho không âm
        self.assertEqual(StockMovement.objects.filter(product=self.p).count(), 1)


# ============================================================================
# BỔ SUNG: các kịch bản kiểm thử ở bảng 3.6.1 của đồ án
# (số trong ngoặc là STT dòng của bảng)
# ============================================================================

class KiemThuGioHangTests(TestCase):
    """STT 1, 2, 3: kiểm tra size, hết hàng, vượt tồn kho khi thêm vào giỏ."""

    def setUp(self):
        self.user = make_user("gh1")
        self.client.login(username="gh1", password=PWD)

    def _them(self, product, size=""):
        return self.client.post(
            reverse("products:add_to_cart", args=[product.id]), {"size": size}, **AJAX)

    def test_01_khong_chon_size_hop_le(self):
        p = Product.objects.create(name="Giay size", sport="chay_bo", price=Decimal("500000"),
                                   stock=5, available_sizes="39,40,41")
        r = self._them(p, size="")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["message"], "Vui lòng chọn size hợp lệ.")
        self.assertEqual(CartItem.objects.count(), 0)

    def test_01b_chon_size_hop_le_thi_them_duoc(self):
        p = Product.objects.create(name="Giay size 2", sport="chay_bo", price=Decimal("500000"),
                                   stock=5, available_sizes="39,40,41")
        r = self._them(p, size="40")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(CartItem.objects.get(product=p).size, "40")

    def test_02_san_pham_het_hang(self):
        p = Product.objects.create(name="Het hang", sport="khac", price=Decimal("100000"), stock=0)
        r = self._them(p)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["message"], "Sản phẩm đã hết hàng.")
        self.assertEqual(CartItem.objects.count(), 0)

    def test_03_vuot_ton_kho(self):
        p = Product.objects.create(name="Con it", sport="khac", price=Decimal("100000"), stock=3)
        CartItem.objects.create(user=self.user, product=p, size="", quantity=3)
        r = self._them(p)
        self.assertEqual(r.status_code, 400)
        self.assertIn("Chỉ còn 3 sản phẩm", r.json()["message"])
        self.assertEqual(CartItem.objects.get(product=p).quantity, 3)   # không bị cộng thêm


class KiemThuDangNhapAjaxTests(TestCase):
    """STT 4 (bản AJAX): người chưa đăng nhập bấm Thêm vào giỏ."""

    def test_04_chua_dang_nhap_bi_yeu_cau_dang_nhap(self):
        p = Product.objects.create(name="SP", sport="khac", price=Decimal("100000"), stock=5)
        r = self.client.post(reverse("products:add_to_cart", args=[p.id]), {"size": ""}, **AJAX)
        self.assertIn(r.status_code, (302, 401))
        self.assertEqual(CartItem.objects.count(), 0)


class KiemThuThanhToanTests(TestCase):
    """STT 5, 6: kiểm tra dữ liệu thanh toán và đặt hàng hợp lệ."""

    def setUp(self):
        self.user = make_user("tt1")
        self.client.login(username="tt1", password=PWD)
        self.p = Product.objects.create(name="Vot thanh toan", sport="cau_long",
                                        price=Decimal("200000"), stock=5)
        CartItem.objects.create(user=self.user, product=self.p, size="", quantity=2)

    def _dat(self, **override):
        data = {"customer_name": "Nguyen Van A", "phone": "0912345678",
                "shipping_address": "123 Nguyen Hue, Quan 1, TPHCM", "payment_method": "cod"}
        data.update(override)
        return self.client.post(reverse("products:checkout"), data)

    def test_05_so_dien_thoai_sai_dinh_dang(self):
        r = self._dat(phone="12345")
        self.assertEqual(r.status_code, 200)                       # ở lại trang thanh toán
        self.assertIn("Số điện thoại không hợp lệ (ví dụ 0912345678).", r.context["errors"])
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(CartItem.objects.filter(user=self.user).count(), 1)  # giỏ còn nguyên

    def test_05b_dia_chi_qua_ngan(self):
        r = self._dat(shipping_address="abc")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Vui lòng nhập địa chỉ nhận hàng đầy đủ.", r.context["errors"])
        self.assertEqual(Order.objects.count(), 0)

    def test_06_dat_hang_hop_le(self):
        r = self._dat()
        self.assertEqual(r.status_code, 302)
        order = Order.objects.get()
        self.assertEqual(order.user, self.user)
        self.assertEqual(order.status, "pending")
        self.assertEqual(order.total_amount, Decimal("400000"))
        self.assertEqual(OrderDetail.objects.get(order=order).price, Decimal("200000"))
        self.p.refresh_from_db()
        self.assertEqual(self.p.stock, 3)                                    # đã trừ kho
        mv = StockMovement.objects.get(product=self.p)
        self.assertEqual((mv.change, mv.reason), (-2, "sale"))               # ghi nhật ký kho
        self.assertEqual(CartItem.objects.filter(user=self.user).count(), 0) # xóa giỏ


class KiemThuTranhTonKhoTests(TestCase):
    """STT 7 (bản tuần tự, chạy được trên SQLite): hai giỏ cùng đặt sản phẩm cuối cùng."""

    def test_07_chi_mot_don_thanh_cong(self):
        p = Product.objects.create(name="Cuoi cung", sport="khac", price=Decimal("100000"), stock=1)
        users = [make_user("tk1"), make_user("tk2")]
        for u in users:
            CartItem.objects.create(user=u, product=p, size="", quantity=1)
        data = {"customer_name": "Nguoi", "phone": "0912345678",
                "shipping_address": "123 Nguyen Hue, Quan 1, TPHCM", "payment_method": "cod"}

        ketqua = []
        for name in ("tk1", "tk2"):
            c = Client()
            c.login(username=name, password=PWD)
            ketqua.append(c.post(reverse("products:checkout"), data))

        self.assertEqual(ketqua[0].status_code, 302)    # người đầu mua được
        self.assertEqual(ketqua[1].status_code, 200)    # người sau bị báo hết hàng
        self.assertTrue(ketqua[1].context["errors"])
        p.refresh_from_db()
        self.assertEqual(p.stock, 0)
        self.assertEqual(Order.objects.count(), 1)


class KiemThuDonHangTests(TestCase):
    """STT 8, 9: hủy đơn và chuyển trạng thái."""

    def setUp(self):
        self.kh = make_user("dh_kh")
        self.nv = make_user("dh_nv", role="staff")
        self.p = Product.objects.create(name="SP don", sport="khac", price=Decimal("100000"), stock=3)

    def _tao_don(self, status="pending", qty=2):
        order = Order.objects.create(
            user=self.kh, customer_name="A", phone="0912345678",
            shipping_address="123 Nguyen Hue, Quan 1, TPHCM",
            total_amount=Decimal("100000") * qty, status=status)
        OrderDetail.objects.create(order=order, product=self.p, quantity=qty, size="",
                                   price=Decimal("100000"))
        return order

    def test_08_khach_huy_don_cho_xu_ly_thi_hoan_kho(self):
        order = self._tao_don("pending", qty=2)          # kho đang là 3 (đã trừ lúc đặt)
        self.client.login(username="dh_kh", password=PWD)
        self.client.post(reverse("products:cancel_order", args=[order.id]))
        order.refresh_from_db()
        self.p.refresh_from_db()
        self.assertEqual(order.status, "cancelled")
        self.assertEqual(self.p.stock, 5)                # hoàn lại 2
        mv = StockMovement.objects.get(product=self.p)
        self.assertEqual((mv.change, mv.reason), (2, "adjust"))

    def test_08b_khach_khong_huy_duoc_don_da_xac_nhan(self):
        order = self._tao_don("confirmed")
        self.client.login(username="dh_kh", password=PWD)
        self.client.post(reverse("products:cancel_order", args=[order.id]))
        order.refresh_from_db()
        self.p.refresh_from_db()
        self.assertEqual(order.status, "confirmed")
        self.assertEqual(self.p.stock, 3)

    def test_09_chuyen_trang_thai_sai_thu_tu_bi_tu_choi(self):
        order = self._tao_don("pending")
        self.client.login(username="dh_nv", password=PWD)
        self.client.post(reverse("products:staff_order_update", args=[order.id]),
                         {"status": "completed"})
        order.refresh_from_db()
        self.assertEqual(order.status, "pending")        # không đổi

    def test_09b_chuyen_trang_thai_dung_thu_tu_duoc_chap_nhan(self):
        order = self._tao_don("pending")
        self.client.login(username="dh_nv", password=PWD)
        self.client.post(reverse("products:staff_order_update", args=[order.id]),
                         {"status": "confirmed"})
        order.refresh_from_db()
        self.assertEqual(order.status, "confirmed")


class KiemThuIoTTests(TestCase):
    """STT 11: thiết bị IoT gửi sai hoặc thiếu token."""

    def _quet(self, **headers):
        return self.client.post(
            reverse("products:device_scan"),
            data=json.dumps({"sku": "ABC123", "quantity": 1, "direction": "in", "device": "test"}),
            content_type="application/json", **headers)

    @override_settings(IOT_DEVICE_TOKEN="token-dung")
    def test_11_sai_token_tra_401(self):
        r = self._quet(HTTP_X_DEVICE_TOKEN="token-sai")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json()["code"], "unauthorized")

    @override_settings(IOT_DEVICE_TOKEN="token-dung")
    def test_11b_thieu_token_tra_401(self):
        r = self._quet()
        self.assertEqual(r.status_code, 401)



class KiemThuQuetLapTests(TestCase):
    """STT 12: quét cùng một mã trong thời gian ngắn thì bị chặn quét lặp."""

    TOKEN = "token-dung"

    def setUp(self):
        self.p = Product.objects.create(name="SP quet", sport="khac", price=Decimal("100000"),
                                        stock=10, sku="SKU-QUET-1")

    def _quet(self):
        return self.client.post(
            reverse("products:device_scan"),
            data=json.dumps({"sku": "SKU-QUET-1", "quantity": 1, "direction": "in", "device": "test"}),
            content_type="application/json", HTTP_X_DEVICE_TOKEN=self.TOKEN)

    @override_settings(IOT_DEVICE_TOKEN="token-dung")
    def test_12_quet_lap_trong_2_giay_bi_chan(self):
        r1 = self._quet()
        r2 = self._quet()
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 409)
        self.assertEqual(r2.json()["code"], "duplicate")
        self.p.refresh_from_db()
        self.assertEqual(self.p.stock, 11)                                   # chỉ cộng 1 lần
        self.assertEqual(StockMovement.objects.filter(product=self.p, reason="iot_scan").count(), 1)

    @override_settings(IOT_DEVICE_TOKEN="token-dung")
    def test_12b_qua_thoi_gian_chan_thi_quet_lai_duoc(self):
        self._quet()
        # Lùi thời điểm của lần quét đầu về 10 giây trước (đã quá 2 giây)
        from datetime import timedelta
        from django.utils import timezone
        StockMovement.objects.filter(product=self.p).update(
            created_at=timezone.now() - timedelta(seconds=10))
        r = self._quet()
        self.assertEqual(r.status_code, 200)
        self.p.refresh_from_db()
        self.assertEqual(self.p.stock, 12)


class KiemThuNhapTepTests(TestCase):
    """STT 13: nhập tệp sản phẩm có dòng lỗi."""

    CSV = (
        "sku,name,sport,brand,price,stock_add\n"
        "SP-1,Vot A,cau_long,Yonex,2500000,10\n"
        "SP-2,Vot B,xyz,Yonex,abc,5\n"          # dòng 3: môn sai + giá không phải số
        "SP-3,Vot C,tennis,Wilson,1800000,7\n"
    )

    def setUp(self):
        make_user("admin1", role="admin")
        self.client.login(username="admin1", password=PWD)

    def _tai(self, content=None, **extra):
        f = SimpleUploadedFile("san_pham.csv", (content or self.CSV).encode("utf-8"),
                               content_type="text/csv")
        return self.client.post(reverse("products:import_products"), {"file": f, **extra})

    def test_13_dong_loi_duoc_bao_theo_so_dong_dong_hop_le_van_nhap(self):
        r = self._tai()
        self.assertEqual(r.status_code, 200)
        rep = r.context["report"]
        self.assertEqual((rep["total"], rep["valid"], rep["error_count"]), (3, 2, 1))
        self.assertEqual(rep["errors"][0]["row"], 3)                  # báo đúng số dòng trong tệp
        self.assertEqual(rep["errors"][0]["name"], "Vot B")
        self.assertEqual(rep["created"], 2)
        self.assertTrue(Product.objects.filter(sku="SP-1").exists())
        self.assertTrue(Product.objects.filter(sku="SP-3").exists())
        self.assertFalse(Product.objects.filter(sku="SP-2").exists())

    def test_13b_che_do_chay_thu_khong_ghi_du_lieu(self):
        r = self._tai(dry_run="on")
        rep = r.context["report"]
        self.assertEqual((rep["valid"], rep["error_count"]), (2, 1))
        self.assertTrue(rep["dry_run"])
        self.assertEqual(Product.objects.count(), 0)

    def test_13c_thieu_cot_bat_buoc_bi_tu_choi(self):
        r = self._tai(content="sku,name,brand\nSP-9,Vot D,Yonex\n")
        self.assertIn("Thiếu cột bắt buộc", r.context["file_error"])
        self.assertEqual(Product.objects.count(), 0)