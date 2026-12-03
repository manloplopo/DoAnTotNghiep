"""Xếp hạng lại danh sách gợi ý cho "hiện đại" và dễ chịu hơn:

  1) MMR (Maximal Marginal Relevance): tránh 4 gợi ý toàn là 4 đôi giày gần như y hệt;
     vẫn ưu tiên món phù hợp nhưng chen thêm món KHÁC loại để khách có lựa chọn.
  2) Khám phá (exploration): thỉnh thoảng đổi 1 vị trí cuối thành món còn hàng nhưng ít người
     xem, để hàng mới / hàng ít tiếng tăm có cơ hội được nhìn thấy (giảm "người giàu càng giàu").

settings.py (tuỳ chọn):
  MMR_LAMBDA = 0.7          # 1.0 = chỉ theo độ phù hợp, nhỏ hơn = đa dạng hơn
  EXPLORATION_RATE = 0.2    # xác suất mỗi lần dành 1 chỗ cho món ít người xem; 0 = tắt
"""

import random

from django.conf import settings
from django.db.models import Count

from products.models import Product
from products.recommendation import semantic


def mmr(ranked, top_n, lam=None):
    """ranked: list[(product_id, độ phù hợp 0..1)] đã xếp giảm dần. Trả về list product_id."""
    lam = getattr(settings, "MMR_LAMBDA", 0.7) if lam is None else lam
    if len(ranked) <= top_n:
        return [pid for pid, _ in ranked]

    ids = [pid for pid, _ in ranked]
    rel = dict(ranked)
    present, S = semantic.pairwise(ids)
    pos = {pid: i for i, pid in enumerate(present)}

    selected = [ids[0]]
    remaining = ids[1:]
    while remaining and len(selected) < top_n:
        best, best_score = None, float("-inf")
        for pid in remaining:
            sims = [S[pos[pid], pos[s]] for s in selected if pid in pos and s in pos]
            score = lam * rel[pid] - (1 - lam) * (max(sims) if sims else 0.0)
            if score > best_score:
                best, best_score = pid, score
        selected.append(best)
        remaining.remove(best)
    return selected


def exploration_pick(exclude_ids=()):
    """Chọn ngẫu nhiên 1 sản phẩm còn hàng, ưu tiên món ít lượt tương tác."""
    rows = list(
        Product.objects.filter(stock__gt=0).exclude(id__in=list(exclude_ids))
        .annotate(n=Count("interactions")).values_list("id", "n")[:500]
    )
    if not rows:
        return None
    ids = [r[0] for r in rows]
    weights = [1.0 / (1 + r[1]) for r in rows]
    return random.choices(ids, weights=weights, k=1)[0]


def maybe_explore(selected, top_n, exclude_ids=(), rate=None):
    """Thỉnh thoảng thay phần tử cuối bằng 1 món 'khám phá'. Giữ nguyên nếu danh sách quá ngắn."""
    rate = getattr(settings, "EXPLORATION_RATE", 0.2) if rate is None else rate
    if rate <= 0 or len(selected) < 3 or len(selected) < top_n or random.random() >= rate:
        return selected
    pick = exploration_pick(set(exclude_ids) | set(selected))
    return selected[:-1] + [pick] if pick else selected