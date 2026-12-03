from decimal import Decimal, InvalidOperation

from django import template

register = template.Library()


@register.filter
def vnd(value):
    """1030000 -> '1.030.000 đ'. Không phụ thuộc LANGUAGE_CODE / USE_I18N / USE_THOUSAND_SEPARATOR."""
    try:
        amount = int(Decimal(value).quantize(Decimal("1")))
    except (InvalidOperation, TypeError, ValueError):
        return ""
    return f"{amount:,}".replace(",", ".") + " đ"