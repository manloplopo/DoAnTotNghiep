from decimal import Decimal, InvalidOperation

from django import template
from django.utils.safestring import mark_safe

register = template.Library()

# Icon SVG đơn giản, viền mảnh (stroke), tự vẽ — không dùng ảnh thật của
# hãng nào để tránh vi phạm bản quyền thương hiệu, và không phụ thuộc
# mạng internet (an toàn khi demo/bảo vệ đồ án dù mất kết nối mạng).
_ICONS = {
    "cau_long": """
        <circle cx="32" cy="20" r="14" fill="none" stroke="currentColor" stroke-width="2.5"/>
        <path d="M32 34 L32 52" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"/>
        <path d="M25 52 L39 52" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"/>
        <path d="M24 16 L40 24 M24 24 L40 16" stroke="currentColor" stroke-width="1.2" opacity="0.6"/>
    """,
    "tennis": """
        <circle cx="32" cy="32" r="18" fill="none" stroke="currentColor" stroke-width="2.5"/>
        <path d="M18 20 Q32 32 18 44" fill="none" stroke="currentColor" stroke-width="2"/>
        <path d="M46 20 Q32 32 46 44" fill="none" stroke="currentColor" stroke-width="2"/>
    """,
    "bong_da": """
        <circle cx="32" cy="32" r="18" fill="none" stroke="currentColor" stroke-width="2.5"/>
        <polygon points="32,22 39,27 36,35 28,35 25,27" fill="none" stroke="currentColor" stroke-width="1.6"/>
        <path d="M32 22 L32 14 M39 27 L46 22 M36 35 L40 43 M28 35 L24 43 M25 27 L18 22"
              stroke="currentColor" stroke-width="1.2" opacity="0.6"/>
    """,
    "chay_bo": """
        <path d="M14 46 Q22 46 26 40 L34 26 Q37 21 43 21 L50 21"
              fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"/>
        <path d="M26 40 L40 40 L46 46 L14 46" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linejoin="round"/>
        <circle cx="43" cy="15" r="4" fill="none" stroke="currentColor" stroke-width="2"/>
    """,
    "gym": """
        <rect x="10" y="28" width="8" height="8" rx="1.5" fill="none" stroke="currentColor" stroke-width="2.2"/>
        <rect x="46" y="28" width="8" height="8" rx="1.5" fill="none" stroke="currentColor" stroke-width="2.2"/>
        <rect x="18" y="24" width="5" height="16" rx="1.5" fill="none" stroke="currentColor" stroke-width="2.2"/>
        <rect x="41" y="24" width="5" height="16" rx="1.5" fill="none" stroke="currentColor" stroke-width="2.2"/>
        <path d="M23 32 L41 32" stroke="currentColor" stroke-width="2.5"/>
    """,
}

_DEFAULT_ICON = """
    <rect x="18" y="18" width="28" height="28" rx="3" fill="none" stroke="currentColor" stroke-width="2.5"/>
"""


@register.simple_tag
def sport_icon(sport_code, size=64):
    """Trả về SVG icon minh họa cho sản phẩm theo môn thể thao."""
    inner = _ICONS.get(sport_code, _DEFAULT_ICON)
    svg = (
        f'<svg width="{size}" height="{size}" viewBox="0 0 64 64" '
        f'xmlns="http://www.w3.org/2000/svg" class="sport-icon">{inner}</svg>'
    )
    return mark_safe(svg)

@register.filter
def vnd(value):
    """670000 -> '670.000 ₫' (dấu chấm ngăn cách hàng nghìn, không phụ thuộc locale)."""
    try:
        number = int(Decimal(str(value)))
    except (InvalidOperation, TypeError, ValueError):
        return ""
    return f"{number:,}".replace(",", ".") + " ₫"