"""Tính RMSE cho bài toán dự đoán điểm, KHÔNG cần thư viện Surprise.
Chỉ dùng numpy, pandas, scikit-learn (đã có sẵn trong dự án).
Các mô hình: trung bình toàn cục, ngẫu nhiên, BaselineOnly (độ lệch người dùng/sản phẩm),
Item-based KNN (cosine) và SVD (phân rã ma trận, huấn luyện bằng SGD).
"""
import numpy as np
from sklearn.metrics.pairwise import cosine_similarity
from sklearn.model_selection import train_test_split


def _rmse(y, p):
    y, p = np.asarray(y, float), np.asarray(p, float)
    return float(np.sqrt(np.mean((y - p) ** 2)))


def _clip(x):
    return np.clip(x, 1, 5)


def rmse_from_frame(frame, seed=42, test_size=0.2, k=40, factors=20, epochs=30):
    """frame: DataFrame có cột user_id, product_id, rating (thang 1-5)."""
    rng = np.random.default_rng(seed)
    train, test = train_test_split(frame, test_size=test_size, random_state=seed)
    train = train.reset_index(drop=True)
    test = test.reset_index(drop=True)
    mu = float(train["rating"].mean())
    sd = float(train["rating"].std() or 1.0)
    y = test["rating"].to_numpy(float)
    results = []

    # 1) Trung bình toàn cục
    results.append(("Trung bình toàn cục (baseline)", _rmse(y, np.full(len(y), mu))))

    # 2) Ngẫu nhiên theo phân phối chuẩn của tập huấn luyện
    results.append(("Ngẫu nhiên (baseline)", _rmse(y, _clip(rng.normal(mu, sd, len(y))))))

    # 3) BaselineOnly: điểm = mu + độ lệch người dùng + độ lệch sản phẩm
    bu, bi = {}, {}
    cnt_i = train.groupby("product_id").size()
    cnt_u = train.groupby("user_id").size()
    for _ in range(10):
        res_i = train["rating"] - mu - train["user_id"].map(bu).fillna(0.0)
        bi = (res_i.groupby(train["product_id"]).sum() / (cnt_i + 10)).to_dict()
        res_u = train["rating"] - mu - train["product_id"].map(bi).fillna(0.0)
        bu = (res_u.groupby(train["user_id"]).sum() / (cnt_u + 15)).to_dict()
    p_base = _clip(mu + test["user_id"].map(bu).fillna(0.0) + test["product_id"].map(bi).fillna(0.0))
    results.append(("BaselineOnly (độ lệch người dùng/sản phẩm)", _rmse(y, p_base)))

    # 4) Item-based KNN (cosine)
    R = train.pivot_table(index="user_id", columns="product_id", values="rating", aggfunc="max", fill_value=0.0)
    S = cosine_similarity(R.T.to_numpy())
    col = {pid: j for j, pid in enumerate(R.columns)}
    row = {uid: j for j, uid in enumerate(R.index)}
    Rv = R.to_numpy()
    preds = []
    for u, i in zip(test["user_id"], test["product_id"]):
        if u not in row or i not in col:
            preds.append(mu)
            continue
        ru = Rv[row[u]]
        rated = np.nonzero(ru)[0]
        rated = rated[rated != col[i]]
        if len(rated) == 0:
            preds.append(mu)
            continue
        sims = S[col[i], rated]
        top = np.argsort(-sims)[:k]
        s, r = sims[top], ru[rated][top]
        preds.append(float((s * r).sum() / s.sum()) if s.sum() > 0 else mu)
    results.append(("Item-based KNN (cosine)", _rmse(y, _clip(np.array(preds)))))

    # 5) SVD (Funk SVD, SGD)
    uid = {u: n for n, u in enumerate(train["user_id"].unique())}
    iid = {i: n for n, i in enumerate(train["product_id"].unique())}
    U = train["user_id"].map(uid).to_numpy()
    I = train["product_id"].map(iid).to_numpy()
    r = train["rating"].to_numpy(float)
    P = rng.normal(0, 0.1, (len(uid), factors))
    Q = rng.normal(0, 0.1, (len(iid), factors))
    bu_a = np.zeros(len(uid))
    bi_a = np.zeros(len(iid))
    lr, reg = 0.01, 0.02
    for _ in range(epochs):
        for n in rng.permutation(len(r)):
            a, b = U[n], I[n]
            err = r[n] - (mu + bu_a[a] + bi_a[b] + P[a] @ Q[b])
            bu_a[a] += lr * (err - reg * bu_a[a])
            bi_a[b] += lr * (err - reg * bi_a[b])
            pa = P[a].copy()
            P[a] += lr * (err * Q[b] - reg * P[a])
            Q[b] += lr * (err * pa - reg * Q[b])
    preds = []
    for u, i in zip(test["user_id"], test["product_id"]):
        a, b = uid.get(u), iid.get(i)
        p = mu
        if a is not None:
            p += bu_a[a]
        if b is not None:
            p += bi_a[b]
        if a is not None and b is not None:
            p += P[a] @ Q[b]
        preds.append(p)
    results.append(("SVD", _rmse(y, _clip(np.array(preds)))))

    return {"n_total": len(frame), "n_train": len(train), "n_test": len(test),
            "results": [{"model": m, "rmse": v} for m, v in results]}


def run_rmse_alt(seed=42, test_size=0.2, source="auto"):
    from products.recommendation.evaluate import _load_rating_frame
    frame, used = _load_rating_frame(source)
    if len(frame) < 50:
        return None
    out = rmse_from_frame(frame, seed=seed, test_size=test_size)
    out["source"] = used
    return out