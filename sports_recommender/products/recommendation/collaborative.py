"""
Collaborative Filtering (CF) — kiểu Item-based, cho hệ thống gợi ý sản
phẩm thể thao.
"""

import pandas as pd
from sklearn.metrics.pairwise import cosine_similarity
from products.models import UserInteraction
from django.core.cache import cache




def get_cached_item_matrix():
    """Lưu ma trận tương đồng Item-Item vào cache để truy vấn tức thì."""
    cache_key = "cf_sim_matrix_df"
    matrix_data = cache.get(cache_key)
    
    if matrix_data is None:
        matrix = _build_user_item_matrix()
        if matrix is None:
            return None, None
        item_matrix = matrix.T
        sim_matrix = cosine_similarity(item_matrix)
        matrix_data = (list(item_matrix.index), sim_matrix)
        # Lưu cache trong 10 phút (600 giây)
        cache.set(cache_key, matrix_data, timeout=600)
        
    return matrix_data

def get_cf_similar_products(product_id: int, top_n: int = 5):
    product_ids, sim_matrix = get_cached_item_matrix()
    if not product_ids or product_id not in product_ids:
        return []

    idx = product_ids.index(product_id)
    scores = list(zip(product_ids, sim_matrix[idx]))
    scores = [s for s in scores if s[0] != product_id]
    scores.sort(key=lambda x: x[1], reverse=True)

    return scores[:top_n]




def _build_user_item_matrix():
    """Trả về ma trận User (hàng) x Product (cột), giá trị là điểm quan tâm."""
    interactions = UserInteraction.objects.all().select_related("product")
    if not interactions.exists():
        return None

    data = []
    for inter in interactions:
        data.append({
            "user_id": inter.user_id,
            "product_id": inter.product_id,
            "score": inter.get_weight(),  # Sử dụng trọng số quy đổi từ models.py
        })

    df = pd.DataFrame(data)
    if df.empty:
        return None

    # Cộng dồn điểm tương tác nếu một user tương tác nhiều lần với 1 sản phẩm
    matrix = df.pivot_table(
        index="user_id", columns="product_id", values="score",
        aggfunc="sum", fill_value=0,
    )
    return matrix



def recommend_for_user_cf(user_id: int, top_n: int = 6):
    """Gợi ý User-to-Item: Tổng hợp điểm quan tâm các sản phẩm dựa trên
    toàn bộ lịch sử hành vi của người dùng.
    """
    matrix, sim_matrix = _get_cached_user_item_data()
    if matrix is None or user_id not in matrix.index:
        return []

    user_scores = matrix.loc[user_id]
    interacted_ids = set(user_scores[user_scores > 0].index)

    candidate_scores = {}
    for pid in interacted_ids:
        weight = user_scores[pid]
        if pid in sim_matrix.index:
            sim_items = sim_matrix[pid].drop(index=list(interacted_ids), errors="ignore")
            for cand_id, sim in sim_items.items():
                candidate_scores[cand_id] = candidate_scores.get(cand_id, 0.0) + (sim * weight)

    ranked = sorted(candidate_scores.items(), key=lambda x: x[1], reverse=True)
    return ranked[:top_n]


def _get_cached_user_item_data():
    """Cache ma trận user-item và ma trận tương đồng item-item (10 phút)."""
    data = cache.get("cf_user_item_data")
    if data is None:
        matrix = _build_user_item_matrix()
        if matrix is None:
            return None, None
        item_matrix = matrix.T
        sim_matrix = pd.DataFrame(
            cosine_similarity(item_matrix),
            index=item_matrix.index, columns=item_matrix.index,
        )
        data = (matrix, sim_matrix)
        cache.set("cf_user_item_data", data, timeout=600)
    return data


