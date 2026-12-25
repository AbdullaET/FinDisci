"""Money helpers.

Amounts are stored as whole paise (integers) so that all arithmetic is exact,
and turned into ``Decimal`` rupees at the edges (parsing, display).
"""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

PAISE = Decimal("100")
TWO_PLACES = Decimal("0.01")


def to_paise(value) -> int:
    """Convert a rupee amount (Decimal, int or numeric string) to whole paise."""
    if isinstance(value, float):
        # Floats only arrive from v1 data; go through str to avoid binary noise.
        value = str(value)
    try:
        rupees = Decimal(value)
    except (InvalidOperation, TypeError) as exc:
        raise ValueError(f"Not a valid amount: {value!r}") from exc
    if not rupees.is_finite():
        raise ValueError(f"Not a valid amount: {value!r}")
    return int((rupees * PAISE).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def from_paise(paise: int) -> Decimal:
    """Convert whole paise to Decimal rupees with two places."""
    return (Decimal(paise) / PAISE).quantize(TWO_PLACES)


def parse_rupees(text: str) -> Decimal:
    """Parse a user-typed rupee amount such as '4,000' or '₹ 1,250.50'."""
    cleaned = (text or "").replace("₹", "").replace(",", "").strip()
    if not cleaned:
        raise ValueError("Amount is required.")
    try:
        amount = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"Not a valid amount: {text!r}") from exc
    if not amount.is_finite():
        raise ValueError(f"Not a valid amount: {text!r}")
    return amount.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def format_inr(value) -> str:
    """Format rupees with Indian digit grouping: 123456.5 -> '₹1,23,456.50'."""
    amount = Decimal(value).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    sign = "-" if amount < 0 else ""
    whole, frac = f"{abs(amount):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return f"{sign}₹{whole}.{frac}"
