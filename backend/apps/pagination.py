"""Page-number pagination shared by the list views."""


def paginate_queryset(qs, request, *, default_size, max_size):
    """Return (items, meta) for the ?page= / ?page_size= query params.

    page is 1-indexed; page_size is clamped to 1..max_size. A missing or
    non-integer value falls back to 1 / default_size.
    """
    try:
        page = max(1, int(request.query_params.get('page', 1)))
    except (ValueError, TypeError):
        page = 1
    try:
        page_size = min(max_size, max(1, int(request.query_params.get('page_size', default_size))))
    except (ValueError, TypeError):
        page_size = default_size

    total = qs.count()
    offset = (page - 1) * page_size
    items = list(qs[offset: offset + page_size])
    has_more = (offset + page_size) < total
    return items, {'page': page, 'page_size': page_size, 'has_more': has_more, 'total': total}
