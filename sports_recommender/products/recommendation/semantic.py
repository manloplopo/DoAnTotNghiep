"""Tìm kiếm / gợi ý theo NGỮ NGHĨA (thay cho so khớp từ khoá cứng).

Hai chế độ, tự chọn, KHÔNG cần cấu hình:
  * "transformer": nếu máy đã cài `sentence-transformers`, dùng mô hình embedding đa ngôn ngữ
      (mặc định paraphrase-multilingual-MiniLM-L12-v2) -> hiểu cả câu như "giày nhẹ đi mưa".
      Cài: pip install sentence-transformers   (lần đầu tự tải mô hình ~470MB)
  * "tfidf" (mặc định khi chưa cài): vector hoá theo cụm ký tự 2-4 trên chữ KHÔNG DẤU
      -> chịu được gõ sai chính tả, thiếu dấu, dính chữ ("caulong", "giay chai bo").

settings.py (tuỳ chọn):
  SEMANTIC_BACKEND = "auto" | "tfidf" | "transformer"     (mặc định "auto")
  SEMANTIC_MODEL   = "paraphrase-multilingual-MiniLM-L12-v2"
  SEMANTIC_REFRESH_SECONDS = 600                            (chỉ mục tự làm mới)
"""

import threading
import time
import unicodedata

import numpy as np
from django.conf import settings
from django.db.models import Count

from products.models import Product

_LOCK = threading.Lock()
_STATE = {"built_at": 0.0, "count": -1, "ids": [], "X": None, "vec": None,
          "kind": None, "model": None, "model_failed": False}


def _cfg(name, default):
    return getattr(settings, name, default)


def _fold(text):
    text = (text or "").lower().replace("đ", "d")
    text = unicodedata.normalize("NFD", text)
    return "".join(c for c in text if unicodedata.category(c) != "Mn")


def _text(p):
    cat = p.category.name if p.category else ""
    return f"{p.name}. {p.get_sport_display()}. {p.brand}. {cat}. {(p.description or '')[:400]}"


def _load_transformer():
    if _cfg("SEMANTIC_BACKEND", "auto") == "tfidf" or _STATE["model_failed"]:
        return None
    if _STATE["model"] is None:
        try:
            from sentence_transformers import SentenceTransformer
            _STATE["model"] = SentenceTransformer(
                _cfg("SEMANTIC_MODEL", "paraphrase-multilingual-MiniLM-L12-v2"))
        except Exception:               # chưa cài / không tải được -> tự dùng tfidf
            _STATE["model_failed"] = True
            return None
    return _STATE["model"]


def _ensure_index():
    """Dựng chỉ mục khi lần đầu, khi số sản phẩm đổi, hoặc quá hạn làm mới."""
    count = Product.objects.count()
    fresh = (time.time() - _STATE["built_at"]) < _cfg("SEMANTIC_REFRESH_SECONDS", 600)
    if _STATE["X"] is not None and _STATE["count"] == count and fresh:
        return _STATE
    with _LOCK:
        products = list(Product.objects.select_related("category"))
        _STATE.update(built_at=time.time(), count=count, ids=[p.id for p in products],
                      X=None, vec=None, kind=None)
        if not products:
            return _STATE
        model = _load_transformer()
        if model is not None:
            X = model.encode([_text(p) for p in products],
                             normalize_embeddings=True, show_progress_bar=False)
            _STATE.update(X=np.asarray(X), kind="transformer")
        else:
            from sklearn.feature_extraction.text import TfidfVectorizer
            vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), sublinear_tf=True)
            _STATE.update(X=vec.fit_transform([_fold(_text(p)) for p in products]),
                          vec=vec, kind="tfidf")
    return _STATE


def backend_name():
    return _ensure_index()["kind"] or "none"


def _scores(vec_query):
    st = _STATE
    if st["kind"] == "tfidf":
        return np.asarray((st["X"] @ vec_query.T).todense()).ravel()
    return st["X"] @ vec_query


def search(query, top_n=6, sport=None, in_stock=True, min_score=None):
    """Tìm sản phẩm theo ý nghĩa câu hỏi. Trả về list[(Product, điểm 0-1)]."""
    st = _ensure_index()
    query = (query or "").strip()
    if st["X"] is None or not query:
        return []
    if st["kind"] == "tfidf":
        q = st["vec"].transform([_fold(query)])
        threshold = 0.18 if min_score is None else min_score
    else:
        q = st["model"].encode([query], normalize_embeddings=True, show_progress_bar=False)[0]
        threshold = 0.35 if min_score is None else min_score

    scores = _scores(q)
    order = np.argsort(-scores)[: max(top_n * 4, 20)]
    by_id = Product.objects.in_bulk([st["ids"][i] for i in order if scores[i] >= threshold])
    out = []
    for i in order:
        if scores[i] < threshold:
            break
        p = by_id.get(st["ids"][i])
        if p is None or (sport and p.sport != sport) or (in_stock and p.stock <= 0):
            continue
        out.append((p, float(scores[i])))
        if len(out) >= top_n:
            break
    return out


def similar(product_id, top_n=5):
    """Sản phẩm giống về ý nghĩa với product_id. Trả về list[(product_id, điểm)]."""
    st = _ensure_index()
    if st["X"] is None or product_id not in st["ids"]:
        return []
    idx = st["ids"].index(product_id)
    scores = _scores(st["X"][idx])
    order = [i for i in np.argsort(-scores) if st["ids"][i] != product_id][:top_n]
    return [(st["ids"][i], float(scores[i])) for i in order]


def pairwise(ids):
    """Ma trận độ giống giữa các sản phẩm trong `ids`. Trả về (ids_có_trong_chỉ_mục, ma_trận)."""
    st = _ensure_index()
    if st["X"] is None:
        return [], np.zeros((0, 0))
    pos = {pid: i for i, pid in enumerate(st["ids"])}
    present = [pid for pid in ids if pid in pos]
    if not present:
        return [], np.zeros((0, 0))
    M = st["X"][[pos[p] for p in present]]
    S = M @ M.T
    S = S.toarray() if hasattr(S, "toarray") else np.asarray(S)
    return present, S