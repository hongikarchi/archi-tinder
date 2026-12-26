"""Board card dicts, built from recommendation.Project rows."""

# Project columns build_board_items reads. A caller that restricts its query
# with .only() includes these (a missed column costs a query per row).
# report_image is left out on purpose: see `_has_report_image` below.
BOARD_ITEM_PROJECT_FIELDS = (
    'project_id', 'name', 'liked_ids', 'created_at', 'visibility',
)


def build_board_items(projects):
    """Board card dicts for an already-paged list of Project rows.

    Shared by the profile board list and GET /liked-boards/. Liked buildings
    only: building_count, cover and thumbnails come from liked_ids. One batched
    thumbnail lookup for the whole slice (no per-board query).
    """
    from apps.recommendation import engine

    # Collect all building_ids needed for image resolution (cover + thumbnails).
    # Per project: take first 7 unique ids from liked_ids ONLY (boards show liked
    # buildings).
    # Cover uses first; thumbnails use up to 6 from the rest.
    def _extract_ids(project):
        liked = [
            (entry if isinstance(entry, str) else entry.get('id', ''))
            for entry in (project.liked_ids or [])
        ]
        # De-dup while preserving order; take first 7 to have cover + 6 thumbs
        seen, result = set(), []
        for bid in liked:
            if bid and bid not in seen:
                seen.add(bid)
                result.append(bid)
                if len(result) == 7:
                    break
        return result

    project_bid_lists = {p.project_id: _extract_ids(p) for p in projects}
    all_bids = list({bid for bids in project_bid_lists.values() for bid in bids})

    # Single batch query for the paged slice's buildings only.
    # Use thumbnail-only fetch (2 columns) instead of full card (17 columns)
    # to avoid transferring heavy text/JSONB fields we don't use here.
    image_map = {}  # canonical_bld_id → image_url
    if all_bids:
        thumbs = engine.get_building_thumbnails(all_bids)
        image_map = {t['canonical_bld_id']: t['image_url'] for t in thumbs}

    items = []
    for p in projects:
        # Callers that deferred report_image (GET /liked-boards/) attach a
        # SQL-computed `_has_report_image`; otherwise read the loaded column.
        has_image = getattr(p, '_has_report_image', None)
        if has_image is None:
            has_image = bool(p.report_image)
        bids = project_bid_lists[p.project_id]
        cover_url = next((image_map.get(bid, '') for bid in bids if image_map.get(bid)), '')
        thumbnails = [image_map[bid] for bid in bids if image_map.get(bid)][:6]
        building_count = len(p.liked_ids or [])
        items.append({
            'project_id':     str(p.project_id),
            'name':           p.name,
            'date':           p.created_at.isoformat(),
            'visibility':     p.visibility,
            'building_count': building_count,
            'cover_image_url': cover_url,
            'thumbnails':     thumbnails,
            # FRONT-PEOPLE-THUMB-1: the board card's cover is the persona report
            # image when the board has one. Only a POINTER ships here —
            # Project.report_image is base64 TEXT (~200KB each) and page_size
            # goes up to 50, so inlining would make one profile response
            # megabytes wide. Same split the /people feed uses.
            # The flag is precomputed (`_has_report_image`) or read from a
            # loaded column, so it costs no extra query.
            'has_report_image': bool(has_image),
            'report_image_url': (
                f'/api/v1/projects/{p.project_id}/report-image/'
                if has_image else ''
            ),
        })
    return items
