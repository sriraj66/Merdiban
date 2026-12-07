"""One way to split long lists into pages, used by every table.

Totals shown under a table are always computed from the whole list, never from the page.
"""
from django.core.paginator import Paginator

SIZES = (25, 50, 100, 200)
DEFAULT_SIZE = 50


def page_size(request) -> int:
    try:
        size = int(request.GET.get("size", DEFAULT_SIZE))
    except (TypeError, ValueError):
        return DEFAULT_SIZE
    return size if size in SIZES else DEFAULT_SIZE


def paginate(request, items, param: str = "page", size: int | None = None):
    """The requested page of ``items`` (a queryset or list). Bad or too-large page numbers give a valid page."""
    page = Paginator(items, size or page_size(request)).get_page(request.GET.get(param))
    page.param = param  # the pager template builds its links with this
    page.sizes = SIZES
    return page
