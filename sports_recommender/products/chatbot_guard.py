"""Lớp "khôn khéo" cho chatbot: trò chuyện ngắn, chặn câu ngoài phạm vi, sửa lỗi gõ nhẹ.

Đầu vào `folded` là chuỗi đã bỏ dấu (hàm fold), `toks` là danh sách từ của nó.
"""
import difflib
import re

SCOPE_HINT = "Mình chỉ hỗ trợ về sản phẩm thể thao và việc mua hàng tại cửa hàng"
EXAMPLE = "\"vợt cầu lông dưới 1 triệu\" hoặc \"giày chạy bộ size 42\""

# Luôn ngoài phạm vi, kể cả khi có nhắc tên môn thể thao
ALWAYS_OFF = [
    "thoi tiet", "ty so", "ket qua tran", "ket qua bong", "lich thi dau", "bang xep hang",
    "bai tho", "bai hat", "bai van", "ke chuyen", "chuyen cuoi", "dich sang", "giai toan",
    "lap trinh", "viet code", "chinh tri", "bau cu", "tong thong", "chung khoan", "bitcoin",
    "xo so", "tu vi", "gia vang", "nau an", "cong thuc mon", "nguoi yeu",
]

# Từ thường gặp khi mua hàng, dù không nằm trong tên sản phẩm
SHOP_WORDS = set("""
giay dep ao quan vot bong tui balo gang tat vo tham binh kinh mu non phu kien do dung cu
nam nu be tre em xanh den trang vang hong tim xam cam nau mau qua tang moi mua ban hang
""".split())

SMALLTALK = [
    (r"(xin )?(chao|hello|hi|hey|alo)( (ban|shop|ad|em|anh|chi))?( (a|oi|nhe))?",
     "Chào bạn! Mình là trợ lý tư vấn của cửa hàng. Bạn đang tìm đồ cho môn nào, ngân sách khoảng bao nhiêu?"),
    (r"(ok |oke |da |vang )?(cam on|thanks|thank you|thank)( (ban|shop|nhe|nhieu|a))*",
     "Rất vui được giúp bạn. Cần xem thêm gì bạn cứ nhắn mình nhé."),
    (r"(tam biet|bye|hen gap lai)( (ban|shop|nhe))*",
     "Chúc bạn mua sắm vui vẻ. Hẹn gặp lại!"),
    (r".*\b(ban la ai|ban ten gi|ban lam duoc gi|giup duoc gi)\b.*",
     "Mình là trợ lý tư vấn của cửa hàng: tìm sản phẩm theo môn, hãng, giá, size; "
     "kiểm tra còn hàng; gợi ý món tương tự và giải đáp giao hàng, đổi trả, thanh toán."),
    (r".*\b(giam gia|bot gia|khuyen mai|ma giam|voucher)\b.*",
     "Mình chưa có thông tin khuyến mãi để báo chính xác cho bạn. Nếu bạn cho mình ngân sách, "
     "mình sẽ tìm món hợp túi tiền nhất."),
    (r".*\b(ngu qua|do ngu|chan qua|te qua|vo dung|khong hieu gi)\b.*",
     "Xin lỗi vì mình chưa giúp đúng ý. Bạn cho mình biết loại sản phẩm và mức giá mong muốn, "
     "mình tìm lại ngay nhé."),
]


def smalltalk(folded):
    """Trả về câu đáp nếu là trò chuyện xã giao / phàn nàn, ngược lại None."""
    s = " ".join(re.findall(r"[a-z0-9]+", folded))
    for pattern, answer in SMALLTALK:
        if re.fullmatch(pattern, s):
            return answer
    return None


def is_always_off(folded):
    s = " " + " ".join(re.findall(r"[a-z0-9]+", folded)) + " "
    return any(f" {p} " in s for p in ALWAYS_OFF)


def build_vocab(rows, brands, cats):
    """Chỉ lấy tên, hãng, loại. KHÔNG lấy mô tả vì chứa quá nhiều từ thông dụng."""
    vocab = set(SHOP_WORDS)
    for r in rows:
        vocab |= r["name_t"]
    for text in list(brands) + list(cats):
        vocab |= set(text.split())
    return vocab


def fix_typos(terms, vocab):
    """'lomg' -> 'long'. Chỉ sửa từ đủ dài và rất giống, để tránh đoán bừa."""
    words = sorted(vocab)
    fixed = []
    for t in terms:
        if t not in vocab and len(t) >= 4:
            near = difflib.get_close_matches(t, words, n=1, cutoff=0.75 if len(t) == 4 else 0.8)
            t = near[0] if near else t
        fixed.append(t)
    return fixed


def is_out_of_scope(terms, vocab, has_filter, has_intent):
    """Ngoài phạm vi khi không có môn/hãng/loại/giá/size, không có ý định mua hàng rõ
    ràng, và không từ nào còn lại liên quan tới hàng của shop."""
    if has_filter:
        return False
    if terms:
        return not any(t in vocab for t in terms)
    return not has_intent


def refusal(count):
    """Đổi cách nói theo số lần hỏi lạc đề liên tiếp."""
    if count <= 1:
        return f"Xin lỗi, câu này nằm ngoài phạm vi hỗ trợ của mình. {SCOPE_HINT}. Bạn thử hỏi {EXAMPLE} nhé."
    return f"{SCOPE_HINT} thôi ạ. Bạn chọn nhanh một mục bên dưới để mình tư vấn nhé."


# Từ đệm khi chat, không phải tên sản phẩm
FILLER = set("shop ad admin em anh chi ban oi nha nhe nhen ha hong ko khong dc duoc vay the nay do day ah uh".split())


def clean_terms(terms):
    return [t for t in terms if t not in FILLER]