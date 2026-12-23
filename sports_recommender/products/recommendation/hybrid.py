"""
Weighted Hybrid Filtering — kết hợp CF và CBF theo trọng số,
tích hợp cơ chế giải quyết Cold-Start và gợi ý cá nhân hóa User-to-Item.
"""

from django.db.models import Count, Avg
from products.models import Product, UserInteraction
from products.recommendation.collaborative import (
    get_cf_similar_products,
    recommend_for_user_cf,
)
from products.recommendation.content_based import get_similar_products
from products.recommendation.trending import get_hot_scores, get_trending_products
from products.recommendation.rerank import maybe_explore, mmr

# Tỉ trọng của tín hiệu "đang hot" (xem nhiều + bán nhiều + nhập/xuất kho) khi gợi ý
# cho người đã có lịch sử. 0 = tắt hẳn, 0.15 = nhẹ nhàng, không lấn át sở thích cá nhân.
TRENDING_BOOST = 0.15


def _normalize(scores: dict) -> dict:
    """Chuẩn hóa min-max các giá trị trong dict về khoảng 0-1."""
    if not scores:
        return {}
    values = list(scores.values())
    lo, hi = min(values), max(values)
    if hi == lo:
        return {k: 1.0 for k in scores}
    return {k: (v - lo) / (hi - lo) for k, v in scores.items()}


def get_popular_products(limit: int = 6):
    """Cold-Start cho khách mới: ưu tiên sản phẩm "đang hot" (xem nhiều + bán nhiều,
    tính cả nhập/xuất kho, còn hàng). Nếu chưa đủ dữ liệu thì bù bằng cách đếm tương tác như cũ."""
    result = [p for p, _score, _reason in get_trending_products(top_n=limit)]
    if len(result) >= limit:
        return result

    have = {p.id for p in result}
    fallback = (
        Product.objects.filter(stock__gt=0).exclude(id__in=have)
        .annotate(
            total_interactions=Count("interactions"),
            avg_rating=Avg("interactions__rating_value")
        )
        .order_by("-total_interactions", "-avg_rating")[: limit - len(result)]
    )
    return result + list(fallback)


def get_hybrid_recommendations(product_id: int, top_n: int = 5, w: float = 0.5):
    """Gợi ý Item-to-Item tại trang chi tiết sản phẩm.
    Có xử lý Cold-start Item: Nếu CF không có dữ liệu, tự động chuyển về 100% CBF.
    """
    cf_results = dict(get_cf_similar_products(product_id, top_n=15))
    cbf_raw = get_similar_products(product_id, top_n=15)
    cbf_results = {pid: score for pid, _name, _sport, score in cbf_raw}

    # Nếu sản phẩm mới chưa có tương tác CF (Cold-start Item) -> Trả về kết quả CBF
    if not cf_results:
        return [(pid, score) for pid, _name, _sport, score in cbf_raw[:top_n]]

    cf_norm = _normalize(cf_results)
    cbf_norm = _normalize(cbf_results)

    all_ids = set(cf_norm) | set(cbf_norm)

    hybrid_scores = {}
    for pid in all_ids:
        score_cf = cf_norm.get(pid, 0.0)
        score_cbf = cbf_norm.get(pid, 0.0)
        hybrid_scores[pid] = w * score_cf + (1 - w) * score_cbf

    ranked = sorted(hybrid_scores.items(), key=lambda x: x[1], reverse=True)
    return ranked[:top_n]


def get_home_recommendations(user, top_n: int = 8, w: float = 0.5):
    """Gợi ý cá nhân hóa User-to-Item cho Trang chủ:
    - Nếu khách vãng lai hoặc User chưa có tương tác -> Trả về Popular Products (Cold-start).
    - Nếu User đã có tương tác -> Kết hợp CF cá nhân hóa và các sản phẩm tương đồng nội dung.
    """
    if user is None:
        return get_popular_products(limit=top_n)

    user_interactions = UserInteraction.objects.filter(user=user)
    if not user_interactions.exists():
        return get_popular_products(limit=top_n)

    # 1. Điểm từ Collaborative Filtering
    cf_recs = dict(recommend_for_user_cf(user.id, top_n=15))

    # 2. Điểm từ Content-based (dựa trên các sản phẩm gần nhất user quan tâm)
    seeds = {}
    for inter in user_interactions.order_by("-created_at")[:8]:
        if inter.action == "rating" and (inter.rating_value or 0) <= 2:
            continue  # bị chê thì không gợi ý món tương tự
        seeds[inter.product_id] = max(seeds.get(inter.product_id, 0), inter.get_weight())

    cbf_scores = {}
    for seed_id, weight in seeds.items():
        for pid, _name, _sport, score in get_similar_products(seed_id, top_n=5):
            cbf_scores[pid] = cbf_scores.get(pid, 0.0) + score * weight

    if not cf_recs and not cbf_scores:
        return get_popular_products(limit=top_n)

    cf_norm = _normalize(cf_recs)
    cbf_norm = _normalize(cbf_scores)

    # Tín hiệu "đang hot": xem nhiều + bán nhiều + nhập/xuất kho nhiều (chỉ hàng còn tồn)
    hot = {pid: score / 100.0 for pid, score in get_hot_scores().items()}

    # Loại bỏ sản phẩm người dùng đã tương tác rồi
    interacted_pids = set(user_interactions.values_list("product_id", flat=True))
    in_stock_ids = set(
        Product.objects.filter(id__in=set(cf_norm) | set(cbf_norm) | set(hot), stock__gt=0)
        .values_list("id", flat=True)
    )
    # Ứng viên = gợi ý cá nhân hoá + vài sản phẩm hot, bỏ hàng đã xem và hàng hết
    all_ids = (set(cf_norm) | set(cbf_norm) | set(hot)) & in_stock_ids
    all_ids = all_ids - interacted_pids

    final_scores = {}
    for pid in all_ids:
        sc_cf = cf_norm.get(pid, 0.0)
        sc_cbf = cbf_norm.get(pid, 0.0)
        personal = w * sc_cf + (1 - w) * sc_cbf
        final_scores[pid] = (1 - TRENDING_BOOST) * personal + TRENDING_BOOST * hot.get(pid, 0.0)

    ranked = sorted(final_scores.items(), key=lambda x: x[1], reverse=True)[:max(top_n * 3, 12)]
    try:
        # Đa dạng hoá (MMR) + chừa 1 chỗ "khám phá"; lỗi gì thì quay về cách xếp cũ
        top = ranked[0][1] if ranked and ranked[0][1] > 0 else 1.0
        sorted_pids = mmr([(pid, sc / top) for pid, sc in ranked], top_n)
        sorted_pids = maybe_explore(sorted_pids, top_n, exclude_ids=interacted_pids)
    except Exception:
        sorted_pids = [pid for pid, _ in ranked[:top_n]]
    
    if not sorted_pids:
        return get_popular_products(limit=top_n)

    products = {p.id: p for p in Product.objects.filter(id__in=sorted_pids)}
    return [products[pid] for pid in sorted_pids if pid in products]




def get_hybrid_recommendations_with_reason(product_id: int, top_n: int = 4, w: float = 0.5):
    """Trả về gợi ý kèm lý do trực quan."""
    cf_results = dict(get_cf_similar_products(product_id, top_n=15))
    cbf_raw = get_similar_products(product_id, top_n=15)
    cbf_results = {pid: score for pid, _name, _sport, score in cbf_raw}

    if not cf_results:
        return [(Product.objects.get(id=pid), round(score * 100), "Cùng đặc trưng môn thể thao") 
                for pid, _name, _sport, score in cbf_raw[:top_n]]

    cf_norm = _normalize(cf_results)
    cbf_norm = _normalize(cbf_results)
    all_ids = set(cf_norm) | set(cbf_norm)

    items = []
    for pid in all_ids:
        sc_cf = cf_norm.get(pid, 0.0)
        sc_cbf = cbf_norm.get(pid, 0.0)
        final_score = w * sc_cf + (1 - w) * sc_cbf
        
        # Xác định lý do dựa vào bên nào đóng góp điểm cao hơn
        if sc_cf > sc_cbf:
            reason = "Người dùng có cùng sở thích cũng quan tâm"
        else:
            reason = "Tương đồng về tính năng & chất liệu"
            
        items.append((pid, final_score, reason))

    items.sort(key=lambda x: x[1], reverse=True)
    sport = Product.objects.get(id=product_id).sport
    allowed = set(Product.objects.filter(stock__gt=0, sport=sport).values_list("id", flat=True))
    items = [x for x in items if x[0] in allowed]
    
    output = []
    max_score = items[0][1] if items and items[0][1] > 0 else 1
    for pid, score, reason in items[:top_n]:
        pct = round(score / max_score * 100)
        output.append((Product.objects.get(id=pid), pct, reason))
    return output