"""AI gợi ý sản phẩm "xem nhiều – mua nhiều" và gợi ý nhập hàng.

Nguồn dữ liệu (có sẵn, không cần nhập tay, không cần bảng mới):
  * UserInteraction : lượt xem / yêu thích / thêm giỏ / mua / đánh giá
  * StockMovement   : nhập kho / xuất kho / bán hàng / quét IoT / hủy đơn

Cách "AI" hoạt động (thống kê có học theo thời gian, dễ giải thích trong đồ án):
  1. Time-decay: hành vi càng gần đây càng có trọng số lớn (bán nửa đời 7 ngày).
  2. Điểm "hot" = 35% mức quan tâm (xem/thích/giỏ/mua) + 50% lượng xuất kho
     + 15% lượng nhập kho (chỉ tính khi sản phẩm có bán ra, để không nhầm hàng tồn).
  3. Dự báo nhu cầu: tốc độ bán/ngày = 60% (7 ngày gần nhất) + 40% (cả cửa sổ 30 ngày)
     -> số ngày kho còn đủ -> số lượng nên nhập thêm.

Mọi tham số đều tuỳ chọn trong settings.py (xem _cfg bên dưới); không khai báo thì dùng mặc định.
Kết quả được cache vài phút nên tự cập nhật mà không cần cron / cài thêm gì.
"""

import math
from collections import defaultdict
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from products.models import Product, StockMovement, UserInteraction

CACHE_KEY = "trending_insights:v1"
RECENT_DAYS = 7
OUT_REASONS = ("sale", "export", "iot_scan")     # lý do làm giảm kho = có nhu cầu
IN_REASONS = ("import", "iot_scan")              # lý do làm tăng kho = nhập hàng

STATUS_ORDER = {"urgent": 0, "soon": 1, "slow": 2, "hot": 3, "ok": 4}
STATUS_LABEL = {
    "urgent": "Nhập gấp",
    "soon": "Nên nhập sớm",
    "slow": "Tồn lâu",
    "hot": "Bán chạy",
    "ok": "Bình thường",
}


def _cfg(name, default):
    return getattr(settings, name, default)


def _blank():
    return {
        "views": 0, "buys": 0, "interest": 0.0,
        "out_qty": 0, "out_recent": 0, "out_decay": 0.0,
        "in_qty": 0, "in_decay": 0.0,
    }


def _decay(age_days, half_life):
    return 0.5 ** (max(age_days, 0.0) / half_life)


def _norm(value, vmax):
    """Chuẩn hoá 0..1 bằng log để một sản phẩm đột biến không lấn át cả danh sách."""
    if value <= 0 or vmax <= 0:
        return 0.0
    return math.log1p(value) / math.log1p(vmax)


def _fmt_rate(rate):
    return f"{rate:.1f}".replace(".", ",")


def compute_insights():
    """Tính số liệu cho TẤT CẢ sản phẩm. Trả về list[dict] thuần (cache được)."""
    now = timezone.now()
    window = int(_cfg("TRENDING_WINDOW_DAYS", 30))
    half = float(_cfg("TRENDING_HALF_LIFE_DAYS", 7))
    lead = int(_cfg("RESTOCK_LEAD_DAYS", 7))       # hàng về mất bao lâu
    cover = int(_cfg("RESTOCK_COVER_DAYS", 14))    # muốn kho đủ bán bao nhiêu ngày
    since = now - timedelta(days=window)
    recent_since = now - timedelta(days=RECENT_DAYS)

    stats = defaultdict(_blank)

    # ---- 1) Hành vi khách hàng ----
    weights = UserInteraction.IMPLICIT_WEIGHTS
    inter_rows = UserInteraction.objects.filter(created_at__gte=since).values_list(
        "product_id", "action", "rating_value", "created_at")
    for pid, action, rating, created in inter_rows.iterator():
        s = stats[pid]
        if action == "rating":
            w = 2.0 if (rating or 0) >= 4 else 0.0     # chỉ đánh giá tốt mới tính là "hot"
        else:
            w = weights.get(action, 0.0)
        age = (now - created).total_seconds() / 86400
        s["interest"] += w * _decay(age, half)
        if action == "view":
            s["views"] += 1
        elif action == "purchase":
            s["buys"] += 1

    # ---- 2) Nhập / xuất kho ----
    move_rows = StockMovement.objects.filter(created_at__gte=since).values_list(
        "product_id", "change", "reason", "note", "created_at")
    for pid, change, reason, note, created in move_rows.iterator():
        s = stats[pid]
        age = (now - created).total_seconds() / 86400
        d = _decay(age, half)
        recent = created >= recent_since
        if change < 0 and reason in OUT_REASONS:
            q = -change
            s["out_qty"] += q
            s["out_decay"] += q * d
            if recent:
                s["out_recent"] += q
        elif change > 0 and reason in IN_REASONS:
            s["in_qty"] += change
            s["in_decay"] += change * d
        elif change > 0 and reason == "adjust" and (note or "").startswith("Hủy đơn"):
            # Đơn bị hủy trả hàng về kho -> trừ lại khỏi lượng bán
            s["out_qty"] -= change
            s["out_decay"] -= change * d
            if recent:
                s["out_recent"] -= change

    products = list(Product.objects.values("id", "stock", "low_stock_threshold", "created_at"))
    for p in products:
        s = stats[p["id"]]
        for k in ("out_qty", "out_recent", "out_decay"):
            s[k] = max(s[k], 0)

    max_interest = max((stats[p["id"]]["interest"] for p in products), default=0)
    max_out = max((stats[p["id"]]["out_decay"] for p in products), default=0)
    max_in = max((stats[p["id"]]["in_decay"] for p in products), default=0)

    rows = []
    for p in products:
        s = stats[p["id"]]
        stock, threshold = p["stock"], p["low_stock_threshold"]
        age_days = max((now - p["created_at"]).days, 1)

        n_int = _norm(s["interest"], max_interest)
        n_out = _norm(s["out_decay"], max_out)
        n_in = _norm(s["in_decay"], max_in) if s["out_decay"] > 0 else 0.0
        hot = round(100 * (0.35 * n_int + 0.50 * n_out + 0.15 * n_in))

        # ---- Dự báo nhu cầu ----
        eff_window = min(window, max(age_days, RECENT_DAYS))
        eff_recent = min(RECENT_DAYS, age_days)
        rate = 0.6 * (s["out_recent"] / eff_recent) + 0.4 * (s["out_qty"] / eff_window)
        days_left = (stock / rate) if rate > 0 else None
        suggest = max(0, math.ceil(rate * cover - stock)) if rate > 0 else 0

        if stock <= 0 and (rate > 0 or s["interest"] > 0):
            status = "urgent"
            suggest = max(suggest, threshold * 2, 1)
        elif rate > 0 and days_left <= lead:
            status = "urgent"
        elif rate > 0 and (days_left <= lead + 7 or stock <= threshold):
            status = "soon"
        elif (rate == 0 and s["interest"] < 1 and stock > max(threshold * 2, 0)
              and stock > 0 and age_days > window):
            status = "slow"
        elif hot >= 60 and rate > 0:
            status = "hot"
        else:
            status = "ok"
        if status in ("urgent", "soon") and suggest <= 0:
            suggest = max(threshold, 1)

        days_txt = f"{int(days_left)}" if days_left is not None else "?"
        if status == "urgent" and stock <= 0:
            msg = (f"Đã hết hàng nhưng khách vẫn đang quan tâm ({s['views']} lượt xem, "
                   f"bán {s['out_qty']} cái trong {window} ngày). Nên nhập thêm khoảng {suggest} cái.")
        elif status == "urgent":
            msg = (f"Bán khoảng {_fmt_rate(rate)} cái/ngày, kho còn {stock} cái, "
                   f"chỉ đủ khoảng {days_txt} ngày. Nên nhập thêm khoảng {suggest} cái ngay.")
        elif status == "soon":
            msg = (f"Kho còn {stock} cái, đủ khoảng {days_txt} ngày. "
                   f"Nên lên kế hoạch nhập thêm khoảng {suggest} cái.")
        elif status == "slow":
            msg = (f"{window} ngày qua chưa bán được cái nào, kho còn {stock} cái. "
                   f"Nên cân nhắc khuyến mãi hoặc tạm ngừng nhập.")
        elif status == "hot":
            msg = f"Bán chạy ({s['out_qty']} cái/{window} ngày), kho còn {stock} cái, tạm đủ dùng."
        else:
            msg = "Hoạt động bình thường."

        rows.append({
            "id": p["id"], "stock": stock, "hot_score": hot,
            "views": s["views"], "buys": s["buys"],
            "sold": s["out_qty"], "imported": s["in_qty"],
            "rate": round(rate, 2),
            "days_left": None if days_left is None else round(days_left, 1),
            "suggest_qty": suggest, "status": status,
            "label": STATUS_LABEL[status], "message": msg,
            "window": window,
        })
    return rows


def get_insights():
    """Lấy số liệu từ cache (tự tính lại sau TRENDING_CACHE_SECONDS, mặc định 5 phút)."""
    data = cache.get(CACHE_KEY)
    if data is None:
        data = compute_insights()
        cache.set(CACHE_KEY, data, int(_cfg("TRENDING_CACHE_SECONDS", 300)))
    return data


def invalidate():
    """Xoá cache để lần mở trang kế tiếp tính lại ngay (tuỳ chọn gọi sau khi nhập/xuất kho)."""
    cache.delete(CACHE_KEY)


# ======================= Dành cho KHÁCH HÀNG =======================

def get_hot_scores(only_in_stock=True):
    """{product_id: điểm hot 0-100} — để hybrid.py trộn thêm tín hiệu "đang hot"."""
    return {r["id"]: r["hot_score"] for r in get_insights()
            if r["hot_score"] > 0 and (not only_in_stock or r["stock"] > 0)}


def _customer_reason(r):
    parts = []
    if r["sold"] > 0:
        parts.append(f"Đã bán {r['sold']} sản phẩm trong {r['window']} ngày qua")
    if r["views"] > 0:
        parts.append(f"{r['views']} lượt xem")
    return " · ".join(parts) or "Đang được quan tâm"


def get_trending_products(top_n=8, sport=None, exclude_ids=(), only_in_stock=True):
    """Sản phẩm được xem nhiều + mua nhiều. Trả về list[(Product, điểm 0-100, lý do)],
    cùng định dạng với get_hybrid_recommendations_with_reason để dùng chung template."""
    exclude = set(exclude_ids)
    ranked = [r for r in get_insights()
              if r["hot_score"] > 0 and r["id"] not in exclude
              and (not only_in_stock or r["stock"] > 0)]
    ranked.sort(key=lambda r: r["hot_score"], reverse=True)

    qs = Product.objects.filter(id__in=[r["id"] for r in ranked])
    if sport:
        qs = qs.filter(sport=sport)
    by_id = qs.in_bulk()

    out = []
    for r in ranked:
        p = by_id.get(r["id"])
        if p is not None:
            out.append((p, r["hot_score"], _customer_reason(r)))
            if len(out) >= top_n:
                break
    return out


# ======================= Dành cho NHÂN VIÊN / CHỦ SHOP =======================

def restock_payload(limit=100):
    """Dữ liệu cho trang 'Gợi ý nhập hàng' (JSON-friendly)."""
    insights = get_insights()
    ids = [r["id"] for r in insights]
    by_id = Product.objects.in_bulk(ids)

    summary = {k: 0 for k in ("urgent", "soon", "slow", "hot")}
    items = []
    for r in insights:
        if r["status"] in summary:
            summary[r["status"]] += 1
        p = by_id.get(r["id"])
        if p is None or r["status"] == "ok":
            continue
        items.append({
            "id": p.id, "name": p.name, "sku": p.sku or "",
            "sport": p.get_sport_display(), "stock": r["stock"],
            "status": r["status"], "label": r["label"], "message": r["message"],
            "suggest_qty": r["suggest_qty"], "days_left": r["days_left"],
            "sold": r["sold"], "views": r["views"], "rate": r["rate"],
            "_order": (STATUS_ORDER[r["status"]],
                       r["days_left"] if r["days_left"] is not None else 9999,
                       -r["hot_score"]),
        })
    items.sort(key=lambda x: x["_order"])
    for it in items:
        del it["_order"]

    def top(key, n=5):
        rows = sorted((r for r in insights if r[key] > 0), key=lambda r: r[key], reverse=True)[:n]
        return [{"name": by_id[r["id"]].name, "value": r[key]} for r in rows if r["id"] in by_id]

    return {
        "updated": timezone.localtime().strftime("%H:%M:%S %d/%m"),
        "window_days": insights[0]["window"] if insights else int(_cfg("TRENDING_WINDOW_DAYS", 30)),
        "summary": summary,
        "items": items[:limit],
        "top_viewed": top("views"),
        "top_sold": top("sold"),
    }