from django import template

register = template.Library()


def _link(query):
    encoded = query.urlencode()
    return f"?{encoded}" if encoded else "?"


@register.simple_tag(takes_context=True)
def page_link(context, page, number):
    """Link to page ``number`` of ``page``, keeping every other filter on the URL (dates, tab, search…).
    Each table has its own query name (page, b2b_page …) so tables on one screen page separately."""
    query = context["request"].GET.copy()
    if str(number) == "1":
        query.pop(page.param, None)
    else:
        query[page.param] = number
    return _link(query)


@register.simple_tag(takes_context=True)
def size_link(context, page, size):
    """Show ``size`` rows per page (starts again at page 1)."""
    query = context["request"].GET.copy()
    query.pop(page.param, None)
    query["size"] = size
    return _link(query)


@register.simple_tag(takes_context=True)
def export_link(context, kind):
    """CSV download link for this screen with its current filters."""
    query = context["request"].GET.copy()
    for k in list(query):
        if k.endswith("page"):
            query.pop(k)
    query["export"] = kind
    return _link(query)


@register.filter
def page_window(page, width=2):
    """Page numbers around the current one, None where numbers are skipped: 1 … 4 5 [6] 7 8 … 31"""
    last, cur = page.paginator.num_pages, page.number
    wanted = {1, last} | set(range(max(1, cur - width), min(last, cur + width) + 1))
    out, prev = [], 0
    for n in sorted(wanted):
        if n - prev > 1:
            out.append(None)
        out.append(n)
        prev = n
    return out


def indian(value, places=2) -> str:
    """1234567.5 -> 12,34,567.50 (Indian digit grouping)."""
    from decimal import Decimal, InvalidOperation

    try:
        d = Decimal(value)
    except (InvalidOperation, TypeError, ValueError):
        return str(value)
    neg = d < 0
    s = f"{abs(d):.{places}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return ("-" if neg else "") + whole + ("." + frac if frac else "")


@register.filter
def absval(value):
    try:
        return abs(value)
    except TypeError:
        return value


@register.filter
def rs(value):
    """Whole rupees for tiles and lists: 4669130.6 -> ₹46,69,131 ; -148554 -> −₹1,48,554."""
    from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

    try:
        d = Decimal(value or 0).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError):
        return str(value)
    return ("−₹" if d < 0 else "₹") + indian(abs(d), 0)


@register.filter
def inr(value):
    return indian(value, 2)


@register.filter
def cell(value, kind):
    """Format one report cell: money (2 places, Indian grouping, blank for 0), qty, date, text."""
    import datetime as dt
    from decimal import Decimal

    if value is None or value == "":
        return ""
    if kind == "money":
        return "" if Decimal(value) == 0 else indian(value, 2)
    if kind == "money0":  # money that shows 0.00
        return indian(value, 2)
    if kind == "qty":
        d = Decimal(value).normalize()
        return "" if d == 0 else f"{d:f}"
    if kind == "int":
        return "" if not value else str(value)
    if isinstance(value, dt.date):
        return value.strftime("%d-%m-%Y")
    return value


@register.simple_tag(takes_context=True)
def with_param(context, key, value):
    """This page's URL with one query parameter changed (pages reset)."""
    query = context["request"].GET.copy()
    for k in list(query):
        if k.endswith("page") or k in ("print", "export"):
            query.pop(k)
    query[key] = value
    return _link(query)


@register.filter
def index(seq, i):
    try:
        return seq[i]
    except (IndexError, KeyError, TypeError):
        return None
