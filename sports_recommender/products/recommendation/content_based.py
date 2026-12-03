"""
Content-based Filtering (CBF) cho hệ thống gợi ý sản phẩm thể thao.

Ý tưởng: mỗi sản phẩm được mô tả bằng một đoạn văn bản ghép từ các thuộc
tính (môn thể thao, thương hiệu, mô tả). Dùng TF-IDF để biến văn bản đó
thành vector số, rồi tính độ tương đồng cosine giữa các sản phẩm.
Sản phẩm nào có vector gần với sản phẩm đang xem nhất thì được gợi ý.
"""

import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from products.models import Product


def _build_product_dataframe():
    """Lấy toàn bộ sản phẩm và ghép thuộc tính thành 1 đoạn văn bản/sản phẩm."""
    products = Product.objects.all().values(
        "id", "name", "sport", "brand", "description"
    )
    df = pd.DataFrame(list(products))
    if df.empty:
        return df

    # Ghép các thuộc tính thành 1 chuỗi văn bản đại diện cho sản phẩm.
    # Lặp lại "sport" và "brand" 2 lần để tăng trọng số cho 2 thuộc tính
    # này so với mô tả tự do (đơn giản nhưng hiệu quả với TF-IDF).
    df["content"] = (
        (df["sport"] + " ") * 2
        + (df["brand"].fillna("") + " ") * 2
        + df["description"].fillna("")
    )
    return df


def get_similar_products(product_id: int, top_n: int = 5):
    """Trả về danh sách top_n sản phẩm tương đồng nhất với product_id,
    kèm điểm tương đồng (0-1), dựa trên đặc trưng nội dung sản phẩm.
    """
    df = _build_product_dataframe()
    if df.empty or product_id not in df["id"].values:
        return []

    vectorizer = TfidfVectorizer()
    tfidf_matrix = vectorizer.fit_transform(df["content"])

    idx = df.index[df["id"] == product_id][0]
    sim_scores = cosine_similarity(tfidf_matrix[idx], tfidf_matrix).flatten()

    # Ghép điểm tương đồng vào dataframe, bỏ chính sản phẩm đang xét,
    # sắp xếp giảm dần rồi lấy top_n.
    df = df.copy()
    df["score"] = sim_scores
    df = df[df["id"] != product_id].sort_values("score", ascending=False)

    return list(
        df.head(top_n)[["id", "name", "sport", "score"]].itertuples(index=False, name=None)
    )