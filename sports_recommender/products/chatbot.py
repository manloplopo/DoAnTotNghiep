"""Chatbot tư vấn sản phẩm cho KHÁCH HÀNG.

Không cần khoá API, không tốn phí: hiểu tiếng Việt (có dấu hoặc không dấu) bằng luật,
rồi gọi lại các bộ gợi ý có sẵn (Hybrid CF+CBF, trending "xem nhiều - mua nhiều",
dữ liệu tồn kho). Mọi câu trả lời đều lấy từ dữ liệu thật của shop.

Hiểu được:  môn thể thao, thương hiệu, loại sản phẩm, ngân sách ("dưới 500k",
"từ 1 đến 2 triệu", "khoảng 800 nghìn"), size ("size 42", "cỡ M"), "rẻ hơn / đắt hơn",
"bán chạy", "gợi ý cho tôi", "sản phẩm tương tự", "còn hàng không", chính sách shop.
"""

import re
import statistics
import unicodedata

from django.core.cache import cache
from django.urls import reverse

from products.models import Product
from products.recommendation.hybrid import (
    get_home_recommendations, get_hybrid_recommendations_with_reason,
)
from products.recommendation import semantic
from products.recommendation.trending import get_insights, get_trending_products
from products.recommendation import llm_intent
from products import chatbot_guard as guard
MAX_CARDS = 4
CATALOG_CACHE = "chatbot_catalog:v1"

# ---- Câu trả lời chính sách: SỬA tại đây cho đúng với cửa hàng của bạn ----
FAQ = {
    "shipping": "Cửa hàng giao hàng toàn quốc. Bạn thanh toán khi nhận hàng (COD) hoặc chuyển "
                "khoản ngân hàng. Muốn biết phí và thời gian giao cụ thể, bạn vui lòng liên hệ cửa hàng.",
    "return": "Nếu sản phẩm bị lỗi, cửa hàng đổi sản phẩm mới cho bạn. Hãy liên hệ cửa hàng "
              "kèm mã đơn hàng để được hỗ trợ nhanh nhất.",
    "payment": "Bạn có 2 cách thanh toán: thanh toán khi nhận hàng (COD) hoặc chuyển khoản ngân hàng. "
               "Chọn ngay ở bước đặt hàng.",
}

SPORT_WORDS = {
    "cau_long": ["cau long", "vot cau", "badminton"],
    "tennis": ["tennis", "quan vot"],
    "bong_da": ["bong da", "da banh", "thu mon", "futsal", "football", "ong quyen"],
    "chay_bo": ["chay bo", "running", "marathon"],
    "gym": ["gym", "tap luyen", "yoga", "ta tay", "fitness", "the hinh"],
}
SPORT_LABEL = dict(Product.SPORT_CHOICES)

STOPWORDS = set("""
tim cho toi minh muon mua can goi y ban co khong la va cua gia duoi tren tu den khoang
nghin ngan trieu tr k m size san pham nao the nhu hay giup voi nhe a oi di xem cac mot
nhung thi duoc loai kieu dang hien tai re hon mac tam xap xi ngan sach it nhat toi da
tro len xuong bao nhieu nao nao vui long lam on xin tu van dum giup minh toi
con hang het ton kho tuong giong khac mau so sanh tot nhat cao cap dat xin nen chi
""".split())

# Cụm nói về Ý ĐỊNH (không phải tên sản phẩm) -> xoá khỏi câu trước khi tách từ khoá
INTENT_PHRASES = [
    "con hang", "het hang", "con khong", "ton kho", "con size", "co san", "tuong tu",
    "san pham khac", "mau khac", "so sanh", "re hon", "gia thap hon", "thap hon", "re nhat",
    "gia re", "tiet kiem", "mac hon", "cao cap", "dat hon", "tot nhat", "goi y", "tu van",
    "nen mua", "cho toi", "danh cho toi", "phu hop voi toi", "ban chay", "pho bien",
]


# ============================ Tiện ích văn bản ============================

def fold(text):
    """Chữ thường + bỏ dấu tiếng Việt: 'Giày Chạy Bộ' -> 'giay chay bo'."""
    text = (text or "").lower().replace("đ", "d")
    text = unicodedata.normalize("NFD", text)
    return "".join(c for c in text if unicodedata.category(c) != "Mn")


def _tokens(text):
    return re.findall(r"[a-z0-9]+", fold(text))


def _has(folded, *phrases):
    padded = f" {folded} "
    return any(f" {p} " in padded for p in phrases)


def money(value):
    return f"{int(value):,}".replace(",", ".") + " đ"


# ============================ Phân tích ngân sách / size ============================

_PRICE_RE = re.compile(
    r"(\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)\s*(trieu|tr|nghin|ngan|k|m|vnd|dong|d)?(?![a-z0-9])")
_MULT = {"k": 1e3, "nghin": 1e3, "ngan": 1e3, "trieu": 1e6, "tr": 1e6, "m": 1e6}
_SIZE_RE = re.compile(r"\b(?:size|sz|co)\s*(\d{2}(?:\.5)?|xxl|xl|xs|s|m|l)\b")


def _to_number(raw):
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw):
        return float(re.sub(r"[.,]", "", raw))
    return float(raw.replace(",", "."))


def parse_size(raw_text):
    low = (raw_text or "").lower()
    m = re.search(r"\b(?:size|sz)\s*(\d{2}(?:\.5)?|xxl|xl|xs|s|m|l)\b", fold(low)) \
        or re.search(r"cỡ\s*(\d{2}(?:\.5)?|xxl|xl|xs|s|m|l)\b", low)
    return m.group(1).upper() if m else None


def parse_price(folded):
    """Trả về (min, max, đoạn_văn_đã_xoá_giá). None nghĩa là không nói tới."""
    s = re.sub(r"(\d+)\s*(tr|trieu)\s*(\d)(?!\d)", r"\1.\3 trieu", folded)   # '2tr5' = 2,5 triệu
    s = _SIZE_RE.sub(" ", s)

    # Khoảng giá "từ 300 đến 800 nghìn": số đầu không ghi đơn vị thì mượn đơn vị của số sau
    rng = re.search(
        r"(\d+(?:[.,]\d+)?)\s*(trieu|tr|nghin|ngan|k|m)?\s*(?:den|toi|-)\s*"
        r"(\d+(?:[.,]\d+)?)\s*(trieu|tr|nghin|ngan|k|m)(?![a-z0-9])", s)
    if rng:
        u2 = rng.group(4)
        a = _to_number(rng.group(1)) * _MULT[rng.group(2) or u2]
        b = _to_number(rng.group(3)) * _MULT[u2]
        s = s[:rng.start()] + " " + s[rng.end():]
        return min(a, b), max(a, b), s

    found = []
    for m in _PRICE_RE.finditer(s):
        unit = m.group(2)
        value = _to_number(m.group(1)) * _MULT.get(unit, 1)
        if unit in _MULT or value >= 10000:          # '42' không đơn vị -> không phải giá
            found.append((value, m.start(), m.end()))
    if not found:
        return None, None, s

    lo = hi = None
    first_before = s[max(0, found[0][1] - 14):found[0][1]]
    last_after = s[found[-1][2]:found[-1][2] + 14]
    if len(found) >= 2:
        a, b = sorted((found[0][0], found[1][0]))
        lo, hi = a, b
    else:
        v = found[0][0]
        if _has(first_before, "duoi", "toi da", "khong qua", "nho hon", "ngan sach") \
                or "tro xuong" in last_after or "do lai" in last_after:
            hi = v
        elif _has(first_before, "tren", "it nhat", "lon hon", "cao hon") or "tro len" in last_after:
            lo = v
        else:                                         # 'khoảng 800k' hoặc chỉ nói số
            lo, hi = v * 0.8, v * 1.2

    for _v, st, en in reversed(found):
        s = s[:st] + " " + s[en:]
    return lo, hi, s


# ============================ Danh mục (cache) ============================

def _catalog():
    data = cache.get(CATALOG_CACHE)
    if data is None:
        rows = []
        for p in Product.objects.select_related("category"):
            name_t = set(_tokens(p.name))
            extra_t = set(_tokens(f"{p.brand} {p.category.name if p.category else ''} {p.description[:300]}"))
            rows.append({
                "id": p.id, "sport": p.sport, "price": int(p.price),
                "n_brand": fold(p.brand).strip(),
                "n_cat": fold(p.category.name).strip() if p.category else "",
                "sizes": [x.upper() for x in p.size_list()],
                "name_t": name_t, "all_t": name_t | extra_t,
            })
        data = {"rows": rows,
                "brands": sorted({r["n_brand"] for r in rows if r["n_brand"]}),
                "cats": sorted({r["n_cat"] for r in rows if r["n_cat"]})}
        cache.set(CATALOG_CACHE, data, 300)
    return data


# ============================ Tạo câu trả lời ============================

def _card(p, note=""):
    return {"id": p.id, "name": p.name, "price": money(p.price), "image": p.image_url or "",
            "url": reverse("products:product_detail", args=[p.id]), "note": note}


def _note_for(p, hot_map):
    if p.stock <= 0:
        return "Tạm hết hàng"
    if hot_map.get(p.id, 0) >= 60:
        return "Đang bán chạy"
    if p.is_low_stock:
        return f"Chỉ còn {p.stock} sản phẩm"
    return ""


def _out(text, products=None, quick=None, links=None, memory=None):
    return {"text": text, "products": products or [], "quick": quick or [],
            "links": links or [], "memory": memory or {}}


DEFAULT_QUICK = ["Sản phẩm bán chạy", "Gợi ý cho tôi", "Đồ cầu lông", "Đồ chạy bộ", "Chính sách đổi trả"]


def _search(filters, include_out=False):
    """Lọc + xếp hạng sản phẩm. Trả về list[Product], có nới dần điều kiện khi không có kết quả."""
    cat = _catalog()
    hot = {r["id"]: r["hot_score"] for r in get_insights()}

    def run(f):
        scored = []
        terms = f.get("terms") or []
        for r in cat["rows"]:
            if f.get("sport") and r["sport"] != f["sport"]:
                continue
            if f.get("brand") and r["n_brand"] != f["brand"]:
                continue
            if f.get("cat") and r["n_cat"] != f["cat"]:
                continue
            if f.get("min") is not None and r["price"] < f["min"]:
                continue
            if f.get("max") is not None and r["price"] > f["max"]:
                continue
            if f.get("size") and f["size"] not in r["sizes"]:
                continue
            score = 0
            for t in terms:
                if t in r["name_t"]:
                    score += 3
                elif t in r["all_t"]:
                    score += 1
            if terms and score == 0:
                continue
            scored.append((score, r))
        return scored

    has_other = any(filters.get(k) for k in ("sport", "brand", "cat", "min", "max", "size"))
    steps = [("", dict(filters))]
    if has_other:   # chỉ có mỗi từ khoá lạ (vd "xyzabc") thì KHÔNG gợi bừa
        steps += [("terms", {**filters, "terms": []}),
                  ("price", {**filters, "terms": [], "min": None, "max": None}),
                  ("size", {**filters, "terms": [], "min": None, "max": None, "size": None})]
    relaxed, scored = "", []
    for relaxed, f in steps:
        scored = run(f)
        if scored:
            break

    ids = [r["id"] for _s, r in scored]
    by_id = Product.objects.in_bulk(ids)
    items = []
    for score, r in scored:
        p = by_id.get(r["id"])
        if p is None or (p.stock <= 0 and not include_out):
            continue
        items.append((score, p))

    sort = filters.get("sort")
    if sort == "cheap":
        items.sort(key=lambda x: (x[1].price, -x[0]))
    elif sort == "pricey":
        items.sort(key=lambda x: (-x[1].price, -x[0]))
    else:
        items.sort(key=lambda x: (-x[0], -hot.get(x[1].id, 0), -(x[1].stock > 0)))
    return [p for _s, p in items][:MAX_CARDS], relaxed, hot


def _describe(f):
    parts = []
    if f.get("sport"):
        parts.append(SPORT_LABEL.get(f["sport"], "").lower())
    if f.get("terms") and not (f.get("sport") or f.get("brand")):
        parts.append(" ".join(f["terms"]))
    if f.get("brand"):
        parts.append(f"hãng {f['brand']}")
    if f.get("max") is not None and f.get("min") is None:
        parts.append(f"dưới {money(f['max'])}")
    elif f.get("min") is not None and f.get("max") is None:
        parts.append(f"từ {money(f['min'])}")
    elif f.get("min") is not None:
        parts.append(f"{money(f['min'])} – {money(f['max'])}")
    if f.get("size"):
        parts.append(f"size {f['size']}")
    return ", ".join(x for x in parts if x)


def reply(message, user=None, product_id=None, memory=None):
    """Hàm chính. Trả về dict {text, products, quick, links, memory}."""
    memory = dict(memory or {})
    raw = (message or "").strip()[:300]
    folded = fold(raw)
    toks = _tokens(raw)

    if not toks:
        return _out("Bạn cần mình tư vấn gì ạ? Bạn có thể chọn nhanh bên dưới hoặc gõ ví dụ: "
                    "\"giày chạy bộ dưới 1 triệu\".", quick=DEFAULT_QUICK, memory=memory)

    current = Product.objects.filter(id=product_id).first() if product_id else None
    hot = {r["id"]: r["hot_score"] for r in get_insights()}

    # ---- Chào hỏi / cảm ơn ----
    talk = guard.smalltalk(folded)
    if talk:
        return _out(talk, quick=DEFAULT_QUICK, memory=memory)
    if guard.is_always_off(folded):
        memory["off"] = memory.get("off", 0) + 1
        return _out(guard.refusal(memory["off"]), quick=DEFAULT_QUICK, memory=memory)

    # ---- Chính sách ----
    if _has(folded, "doi tra", "doi hang", "hoan tra", "bao hanh", "doi san pham"):
        return _out(FAQ["return"], quick=DEFAULT_QUICK, memory=memory)
    if _has(folded, "giao hang", "van chuyen", "ship", "phi ship", "bao lau"):
        return _out(FAQ["shipping"], quick=DEFAULT_QUICK, memory=memory)
    if _has(folded, "thanh toan", "cod", "chuyen khoan", "tra tien"):
        return _out(FAQ["payment"], quick=DEFAULT_QUICK, memory=memory)
    if _has(folded, "don hang", "theo doi don", "tra cuu don", "don cua toi"):
        return _out("Bạn xem trạng thái đơn hàng ở trang Đơn hàng của tôi nhé.",
                    links=[{"label": "Xem đơn hàng của tôi", "url": reverse("products:my_orders")}],
                    quick=DEFAULT_QUICK, memory=memory)

    # ---- Bán chạy ----
    if _has(folded, "ban chay", "hot", "pho bien", "nhieu nguoi", "xu huong", "duoc quan tam", "mua nhieu", "xem nhieu"):
        rows = get_trending_products(top_n=MAX_CARDS, sport=_detect_sport(folded))
        if rows:
            cards = [_card(p, reason) for p, _s, reason in rows]
            return _out("Đây là những sản phẩm đang được nhiều người xem và mua nhất:",
                        cards, ["Gợi ý cho tôi", "Rẻ hơn", "Chính sách đổi trả"], memory=memory)

    # ---- Phân tích bộ lọc ----
    lo, hi, rest = parse_price(folded)
    size = parse_size(raw)
    sport = _detect_sport(folded)
    cat = _catalog()
    brand = next((b for b in cat["brands"] if _has(folded, b)), None)
    category = next((c for c in cat["cats"] if _has(folded, c)), None)

    consumed = set()
    for kw_list in ([k for v in SPORT_WORDS.values() for k in v] + [brand or "", category or ""]):
        for t in kw_list.split():
            consumed.add(t)
    for ph in INTENT_PHRASES:
        rest = re.sub(rf"\b{ph}\b", " ", rest)
    terms = [t for t in _tokens(rest)
             if t not in STOPWORDS and t not in consumed and len(t) > 1 and not t.isdigit()]

    wants_cheaper = _has(folded, "re hon", "gia thap hon", "thap hon", "re nhat", "gia re", "tiet kiem")
    wants_pricey = _has(folded, "mac hon", "cao cap", "dat hon", "xin hon", "tot nhat")
    wants_similar = _has(folded, "tuong tu", "giong", "san pham khac", "mau khac", "so sanh")
    wants_stock = _has(folded, "con hang", "het hang", "con khong", "ton kho", "con size", "con khong ban", "co san")
    wants_personal = _has(folded, "cho toi", "danh cho toi", "phu hop voi toi", "goi y", "tu van", "nen mua")
    ai = llm_intent.parse(raw, memory, current, cat["brands"], cat["cats"])
    if ai:
        lo = ai["min"] if ai["min"] is not None else lo
        hi = ai["max"] if ai["max"] is not None else hi
        size = ai["size"] or size
        sport = ai["sport"] or sport
        brand = ai["brand"] or brand
        category = ai["category"] or category
        if ai["keywords"]:
            terms = [t for k in ai["keywords"] for t in _tokens(k)
                     if t not in STOPWORDS and len(t) > 1]
        wants_cheaper = wants_cheaper or ai["intent"] == "cheaper"
        wants_pricey = wants_pricey or ai["intent"] == "pricier"
        wants_similar = wants_similar or ai["intent"] == "similar"
        wants_stock = wants_stock or ai["intent"] == "stock"
        wants_personal = wants_personal or ai["intent"] == "personal"

    vocab = guard.build_vocab(cat["rows"], cat["brands"], cat["cats"])
    terms = guard.fix_typos(guard.clean_terms(terms), vocab)
    has_filter = bool(sport or brand or category or size or lo is not None or hi is not None)
    has_intent = (wants_cheaper or wants_pricey or wants_similar or wants_stock
                  or wants_personal or _has(folded, "size", "co nao"))
    if guard.is_out_of_scope(terms, vocab, has_filter, has_intent):
        memory["off"] = memory.get("off", 0) + 1
        return _out(guard.refusal(memory["off"]), quick=DEFAULT_QUICK, memory=memory)
    memory.pop("off", None)
    has_new = bool(sport or brand or category or terms)

    # ---- Sản phẩm đang xem: tương tự / còn hàng / size ----
    if current and not has_new:
        if wants_similar:
            rows = get_hybrid_recommendations_with_reason(current.id, top_n=MAX_CARDS)
            if rows:
                cards = [_card(p, reason) for p, _pct, reason in rows]
                return _out(f"Những sản phẩm gần giống \"{current.name}\":", cards,
                            ["Rẻ hơn", "Sản phẩm bán chạy"], memory=memory)
        if wants_stock or size or _has(folded, "size", "co nao"):
            sizes = ", ".join(current.size_list()) or "không phân size"
            if current.stock <= 0:
                rows = get_hybrid_recommendations_with_reason(current.id, top_n=3)
                cards = [_card(p, reason) for p, _pct, reason in rows]
                return _out(f"\"{current.name}\" hiện đã hết hàng. Bạn có thể tham khảo những món tương tự:",
                            cards, ["Sản phẩm bán chạy"], memory=memory)
            txt = f"\"{current.name}\" còn {current.stock} sản phẩm. Size có sẵn: {sizes}."
            if size and current.size_list() and size not in [x.upper() for x in current.size_list()]:
                txt += f" Hiện chưa có size {size}."
            return _out(txt, quick=["Sản phẩm tương tự", "Chính sách đổi trả"], memory=memory)

    # ---- Rẻ hơn / đắt hơn (theo lần tìm trước) ----
    if (wants_cheaper or wants_pricey) and not has_new and lo is None and hi is None:
        prev = dict(memory.get("filters") or {})
        prices = memory.get("last_prices") or []
        if prev or prices:
            mid = statistics.median(prices) if prices else None
            if wants_cheaper:
                prev["max"] = int(mid * 0.85) if mid else prev.get("max")
                prev["min"] = None
                prev["sort"] = "cheap"
            else:
                prev["min"] = int(mid * 1.15) if mid else prev.get("min")
                prev["max"] = None
                prev["sort"] = "pricey"
            return _run_search(prev, memory, include_out=False,
                               follow="cheaper" if wants_cheaper else "pricier")
        rows = _sorted_by_price(wants_cheaper)
        return _out("Đây là một số lựa chọn " + ("giá tốt" if wants_cheaper else "cao cấp") + " của cửa hàng:",
                    [_card(p, _note_for(p, hot)) for p in rows], DEFAULT_QUICK, memory=memory)

    # ---- Gợi ý cá nhân hoá ----
    if (wants_personal or wants_similar) and not has_new and lo is None and hi is None and not size:
        recs = list(get_home_recommendations(user, top_n=MAX_CARDS, w=0.5))
        if user:
            txt = "Dựa trên những gì bạn đã xem và quan tâm, mình gợi ý:"
        else:
            txt = ("Bạn chưa đăng nhập nên mình gợi ý những món đang được nhiều người quan tâm. "
                   "Đăng nhập để mình gợi ý đúng gu của bạn hơn:")
        if recs:
            return _out(txt, [_card(p, _note_for(p, hot)) for p in recs],
                        ["Sản phẩm bán chạy", "Rẻ hơn"], memory=memory)

    # ---- Tìm kiếm theo yêu cầu ----
    filters = {}
    if has_new:
        filters = {"sport": sport, "brand": brand, "cat": category, "terms": terms}
    elif lo is not None or hi is not None or size:
        filters = dict(memory.get("filters") or {})       # chỉ nói thêm giá/size -> tinh chỉnh lần trước
    if lo is not None or hi is not None:
        filters["min"], filters["max"] = lo, hi
    if size:
        filters["size"] = size
    if wants_cheaper:
        filters["sort"] = "cheap"
    elif wants_pricey:
        filters["sort"] = "pricey"
    filters = {k: v for k, v in filters.items() if v not in (None, "", [])}

    if filters:
        return _run_search(filters, memory, include_out=wants_stock, raw=raw)

    sem = _semantic_fallback(raw, memory)
    if sem:
        return sem
    return _out("Mình chưa hiểu rõ ý bạn. Bạn thử nói môn thể thao, loại sản phẩm hoặc ngân sách, "
                "ví dụ: \"vợt cầu lông dưới 1 triệu\" hoặc \"giày chạy bộ size 42\".",
                quick=DEFAULT_QUICK, memory=memory)


def _semantic_fallback(raw, memory, sport=None):
    """Khi luật không tìm ra gì: tìm theo NGỮ NGHĨA (chịu gõ sai/thiếu dấu, hiểu cả câu)."""
    try:
        rows = semantic.search(raw, top_n=MAX_CARDS, sport=sport)
    except Exception:
        return None
    if not rows:
        return None
    hot = {r["id"]: r["hot_score"] for r in get_insights()}
    return _out("Mình không thấy đúng từ khoá, nhưng những sản phẩm này có vẻ gần với ý bạn:",
                [_card(p, _note_for(p, hot)) for p, _s in rows],
                ["Rẻ hơn", "Sản phẩm bán chạy"], memory=memory)


def _detect_sport(folded):
    for key, words in SPORT_WORDS.items():
        if _has(folded, *words):
            return key
    return None


def _sorted_by_price(cheap=True):
    qs = Product.objects.filter(stock__gt=0).order_by("price" if cheap else "-price")
    return list(qs[:MAX_CARDS])


def _run_search(filters, memory, include_out=False, follow="", raw=""):
    products, relaxed, hot = _search(filters, include_out=include_out)
    memory = dict(memory)
    if raw and (not products or relaxed == "terms") and filters.get("terms"):
        sem = _semantic_fallback(raw, memory, sport=filters.get("sport"))
        if sem:
            return sem
    if not products:
        return _out("Mình chưa tìm thấy sản phẩm phù hợp. Bạn thử đổi từ khoá hoặc nới ngân sách nhé, "
                    "hoặc xem những món đang bán chạy.", quick=DEFAULT_QUICK, memory=memory)

    desc = _describe(filters)
    if relaxed == "terms":
        group = _describe({**filters, "terms": []}) or "này"
        text = f"Mình chưa thấy đúng món bạn tả, nhưng đây là vài lựa chọn trong nhóm {group}:"
    elif relaxed == "price" and follow:
        text = ("Chưa có món nào rẻ hơn nữa trong nhóm này. Đây là những món giá thấp nhất:"
                if follow == "cheaper" else
                "Chưa có món nào cao cấp hơn trong nhóm này. Đây là những món giá cao nhất:")
    elif relaxed == "price":
        text = "Chưa có sản phẩm đúng khoảng giá này. Đây là những món gần nhất mình tìm được:"
    elif include_out:
        text = "Tình trạng sản phẩm bạn hỏi:"
    elif relaxed == "size":
        text = "Chưa có đúng size bạn cần. Đây là những món gần nhất mình tìm được:"
    else:
        text = f"Mình tìm được {len(products)} sản phẩm" + (f" ({desc})" if desc else "") + ":"

    memory["filters"] = {k: v for k, v in filters.items() if k not in ("sort",)}
    memory["last_prices"] = [int(p.price) for p in products]
    return _out(text, [_card(p, _note_for(p, hot)) for p in products],
                ["Rẻ hơn", "Đắt hơn", "Sản phẩm bán chạy"], memory=memory)