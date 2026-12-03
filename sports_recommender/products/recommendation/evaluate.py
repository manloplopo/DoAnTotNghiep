"""
Đánh giá định lượng và so sánh 3 phương pháp gợi ý: Collaborative
Filtering (CF), Content-based Filtering (CBF) và Weighted Hybrid.

Phương pháp đánh giá (Leave-one-out):
    Với mỗi người dùng có từ 2 sản phẩm tương tác trở lên, giữ lại ngẫu
    nhiên 1 sản phẩm làm "sản phẩm test" (giả định đây là sản phẩm người
    dùng thực sự quan tâm), phần còn lại dùng làm "lịch sử" (train) để
    tính điểm gợi ý. Nếu mô hình xếp sản phẩm test vào top-K gợi ý dựa
    trên lịch sử đó, tính là 1 lượt "trúng" (hit).

Chỉ số đánh giá (tính trung bình trên toàn bộ người dùng test):
    Recall@K    = tỉ lệ user có sản phẩm test nằm trong top-K gợi ý
    Precision@K = Recall@K / K (vì mỗi user chỉ có đúng 1 sản phẩm liên
                  quan trong tập test, đây là cách quy đổi chuẩn cho
                  trường hợp 1-relevant-item-per-user)
    F1@K        = trung bình điều hòa của Precision@K và Recall@K

Đây là phương pháp đánh giá phổ biến cho hệ gợi ý khi không có nhãn
"đúng/sai" tường minh, chỉ có dữ liệu hành vi (implicit feedback).
"""

import random

import pandas as pd
from sklearn.metrics.pairwise import cosine_similarity

from products.models import Product, UserInteraction
from products.recommendation.content_based import _build_product_dataframe
from sklearn.feature_extraction.text import TfidfVectorizer


def _load_all_interactions():
    interactions = UserInteraction.objects.all().select_related("product")
    data = []
    for inter in interactions:
        data.append({
            "user_id": inter.user_id,
            "product_id": inter.product_id,
            "score": inter.get_weight(),  # Dùng trực tiếp hàm quy đổi trọng số từ models.py
        })
    return pd.DataFrame(data)


def _train_test_split(df: pd.DataFrame, seed: int = 42):
    """Với mỗi user có >=2 sản phẩm khác nhau, giữ ngẫu nhiên 1 sản phẩm
    làm test, trả về (train_df, dict user_id -> test_product_id)."""
    rng = random.Random(seed)
    test_items = {}
    test_row_indexes = []

    for user_id, group in df.groupby("user_id"):
        products = group["product_id"].unique().tolist()
        if len(products) < 2:
            continue  # không đủ dữ liệu để vừa train vừa test
        test_product = rng.choice(products)
        test_items[user_id] = test_product
        # Loại toàn bộ dòng của user-product này ra khỏi train
        idx = group[group["product_id"] == test_product].index
        test_row_indexes.extend(idx)

    train_df = df.drop(index=test_row_indexes)
    return train_df, test_items


def _build_cf_matrix(train_df: pd.DataFrame):
    matrix = train_df.pivot_table(
        index="user_id", columns="product_id", values="score",
        aggfunc="sum", fill_value=0,
    )
    item_matrix = matrix.T
    sim = cosine_similarity(item_matrix)
    return pd.DataFrame(sim, index=item_matrix.index, columns=item_matrix.index)


def _build_cbf_matrix():
    df = _build_product_dataframe()
    vectorizer = TfidfVectorizer()
    tfidf = vectorizer.fit_transform(df["content"])
    sim = cosine_similarity(tfidf)
    return pd.DataFrame(sim, index=df["id"], columns=df["id"])


def _normalize_series(s: pd.Series) -> pd.Series:
    if s.empty or s.max() == s.min():
        return s * 0 + 1.0
    return (s - s.min()) / (s.max() - s.min())


def _evaluate_config(train_df, test_items, cf_matrix, cbf_matrix, w, top_k):
    """w=1.0 -> thuần CF, w=0.0 -> thuần CBF, 0<w<1 -> Hybrid."""
    all_product_ids = set(Product.objects.values_list("id", flat=True))
    hits = 0
    evaluated_users = 0

    user_train_items = train_df.groupby("user_id")["product_id"].apply(set)

    for user_id, test_product in test_items.items():
        train_items = user_train_items.get(user_id, set())
        candidates = list(all_product_ids - train_items)
        if test_product not in candidates or not train_items:
            continue

        cf_scores, cbf_scores = {}, {}
        for c in candidates:
            cf_vals = [cf_matrix.loc[c, i] for i in train_items
                       if c in cf_matrix.index and i in cf_matrix.columns]
            cbf_vals = [cbf_matrix.loc[c, i] for i in train_items
                        if c in cbf_matrix.index and i in cbf_matrix.columns]
            cf_scores[c] = sum(cf_vals) / len(cf_vals) if cf_vals else 0.0
            cbf_scores[c] = sum(cbf_vals) / len(cbf_vals) if cbf_vals else 0.0

        cf_norm = _normalize_series(pd.Series(cf_scores))
        cbf_norm = _normalize_series(pd.Series(cbf_scores))
        final_scores = w * cf_norm + (1 - w) * cbf_norm

        top_items = final_scores.sort_values(ascending=False).head(top_k).index.tolist()

        evaluated_users += 1
        if test_product in top_items:
            hits += 1

    if evaluated_users == 0:
        return None

    recall = hits / evaluated_users
    precision = recall / top_k
    f1 = 0.0 if (precision + recall) == 0 else 2 * precision * recall / (precision + recall)
    return {
        "users_evaluated": evaluated_users,
        "hits": hits,
        "precision": precision,
        "recall": recall,
        "f1": f1,
    }


def run_comparison(top_k: int = 3, weights=(0.0, 0.3, 0.5, 0.7, 1.0), seed: int = 42):
    """Chạy đánh giá cho danh sách trọng số w, trả về list kết quả để in bảng.
    w=0.0 tương đương thuần CBF, w=1.0 tương đương thuần CF.
    """
    df = _load_all_interactions()
    train_df, test_items = _train_test_split(df, seed=seed)

    cf_matrix = _build_cf_matrix(train_df)
    cbf_matrix = _build_cbf_matrix()

    results = []
    for w in weights:
        res = _evaluate_config(train_df, test_items, cf_matrix, cbf_matrix, w, top_k)
        if res:
            res["w"] = w
            results.append(res)
    return results

    # ===================== BƯỚC 9: BASELINE VÀ RMSE =====================

def _metrics(hits, evaluated, top_k):
    """Quy đổi số lượt trúng thành Precision/Recall/F1 (cùng công thức _evaluate_config)."""
    recall = hits / evaluated
    precision = recall / top_k
    f1 = 0.0 if (precision + recall) == 0 else 2 * precision * recall / (precision + recall)
    return {
        "users_evaluated": evaluated,
        "hits": hits,
        "precision": precision,
        "recall": recall,
        "f1": f1,
    }


def _evaluate_baselines(train_df, test_items, top_k):
    """Hai phương án cơ sở, dùng CÙNG cách chia dữ liệu với các mô hình khác:
    - Phổ biến: gợi ý các sản phẩm được nhiều người dùng tương tác nhất ở tập train.
    - Ngẫu nhiên: gợi ý ngẫu nhiên (tính theo kỳ vọng toán học, không phụ thuộc may rủi).
    """
    all_product_ids = set(Product.objects.values_list("id", flat=True))
    popularity = train_df.groupby("product_id")["user_id"].nunique()
    user_train_items = train_df.groupby("user_id")["product_id"].apply(set)

    pop_hits = 0
    rand_hits = 0.0
    evaluated = 0
    for user_id, test_product in test_items.items():
        train_items = user_train_items.get(user_id, set())
        candidates = all_product_ids - train_items
        if test_product not in candidates or not train_items:
            continue  # cùng điều kiện lọc như _evaluate_config

        ranked = sorted(candidates, key=lambda pid: (-int(popularity.get(pid, 0)), pid))
        evaluated += 1
        if test_product in ranked[:top_k]:
            pop_hits += 1
        rand_hits += min(top_k, len(candidates)) / len(candidates)

    if evaluated == 0:
        return None, None
    return _metrics(pop_hits, evaluated, top_k), _metrics(rand_hits, evaluated, top_k)


def run_full_evaluation(top_k: int = 3, weights=(0.0, 0.3, 0.5, 0.7, 1.0), seed: int = 42):
    """Chạy CBF, CF, Hybrid và 2 baseline trên CÙNG một lần chia dữ liệu."""
    df = _load_all_interactions()
    if df.empty:
        return None
    train_df, test_items = _train_test_split(df, seed=seed)
    if not test_items:
        return None

    cf_matrix = _build_cf_matrix(train_df)
    cbf_matrix = _build_cbf_matrix()

    sweep = []
    for w in weights:
        res = _evaluate_config(train_df, test_items, cf_matrix, cbf_matrix, w, top_k)
        if res:
            res["w"] = w
            sweep.append(res)

    popular, random_ = _evaluate_baselines(train_df, test_items, top_k)
    return {"seed": seed, "top_k": top_k, "sweep": sweep, "popular": popular, "random": random_}


def _load_rating_frame(source="auto", min_explicit=200):
    """Bảng (user, product, rating) cho bài toán dự đoán điểm.
    - 'rating': chỉ dùng đánh giá sao thật (1-5).
    - 'score' : dùng điểm quan tâm quy đổi từ mọi hành vi (thang 1-5), lấy điểm cao nhất mỗi cặp.
    - 'auto'  : dùng 'rating' nếu có đủ đánh giá sao, ngược lại dùng 'score'.
    """
    rows = []
    for inter in UserInteraction.objects.all():
        rows.append({
            "user_id": inter.user_id,
            "product_id": inter.product_id,
            "action": inter.action,
            "score": inter.get_weight(),
        })
    df = pd.DataFrame(rows)
    if df.empty:
        return df, "none"

    explicit = df[df["action"] == "rating"]
    if source == "rating" or (source == "auto" and len(explicit) >= min_explicit):
        frame = explicit.groupby(["user_id", "product_id"], as_index=False)["score"].max()
        used = "rating"
    else:
        frame = df.groupby(["user_id", "product_id"], as_index=False)["score"].max()
        used = "score"
    return frame.rename(columns={"score": "rating"}), used


def run_rmse(seed: int = 42, test_size: float = 0.2, source: str = "auto"):
    """Huấn luyện các mô hình dự đoán điểm bằng Surprise và tính RMSE trên tập kiểm tra."""
    import numpy as np
    from surprise import BaselineOnly, Dataset, KNNBasic, NormalPredictor, Reader, SVD, accuracy
    from surprise.model_selection import train_test_split as surprise_split

    frame, used = _load_rating_frame(source)
    if len(frame) < 50:
        return None

    np.random.seed(seed)
    reader = Reader(rating_scale=(1, 5))
    data = Dataset.load_from_df(frame[["user_id", "product_id", "rating"]], reader)
    trainset, testset = surprise_split(data, test_size=test_size, random_state=seed)

    # Baseline đơn giản nhất: luôn dự đoán điểm trung bình của tập train
    mean_rating = trainset.global_mean
    squared_errors = [(true_r - mean_rating) ** 2 for (_u, _i, true_r) in testset]
    results = [{
        "model": "Trung bình toàn cục (baseline)",
        "rmse": float(np.sqrt(np.mean(squared_errors))),
    }]

    algorithms = [
        ("Ngẫu nhiên (baseline)", NormalPredictor()),
        ("BaselineOnly (độ lệch người dùng/sản phẩm)", BaselineOnly(verbose=False)),
        ("Item-based KNN (cosine)", KNNBasic(
            sim_options={"name": "cosine", "user_based": False}, verbose=False)),
        ("SVD", SVD(random_state=seed)),
    ]
    for name, algo in algorithms:
        algo.fit(trainset)
        predictions = algo.test(testset)
        results.append({"model": name, "rmse": float(accuracy.rmse(predictions, verbose=False))})

    return {
        "source": used,
        "n_total": len(frame),
        "n_train": trainset.n_ratings,
        "n_test": len(testset),
        "results": results,
    }
