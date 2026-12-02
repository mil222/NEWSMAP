"""Resolve other members of a news group in stored embedding similarity order."""
import math


def _rank_candidates(connection, anchor, candidates):
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT candidate.url, 1 - (candidate.vector <=> reference.vector) AS similarity
            FROM public.news_embeddings AS candidate
            CROSS JOIN (SELECT vector FROM public.news_embeddings WHERE url = %s) AS reference
            WHERE candidate.url = ANY(%s)
            ORDER BY candidate.vector <=> reference.vector, candidate.url
        """, (anchor.article["url"], list(candidates)))
        return cursor.fetchall()


async def resolve_group_fallbacks(items, all_items, templates, resolutions, *,
                                  cached_coordinate, resolve_facilities, connection_factory, inside_seoul):
    by_url = {item.article.get("url"): item for item in all_items}
    replacements = {}
    for anchor in items:
        template = templates.get(anchor.marker_id)
        if not template or resolutions.get(anchor.marker_id, (None, None))[0] is not None:
            continue
        members = {source["url"] for step in template["event"]["steps"] for source in step["sources"]}
        candidates = {url: by_url[url] for url in sorted(members - {anchor.article["url"]})
                      if url in by_url and by_url[url].location.get("facility_name")
                      and by_url[url].location.get("coordinate_precision") != "district"}
        if not candidates:
            continue
        with connection_factory() as connection:
            ranked = _rank_candidates(connection, anchor, candidates)
        for url, similarity in ranked:
            if similarity is None or not math.isfinite(similarity):
                continue
            member = candidates[url]
            # Use the same cache, name shortening and address filter as anchors.
            coordinate, reason = cached_coordinate(member), None
            if coordinate is None:
                result = await resolve_facilities([member])
                coordinate, reason = result[member.marker_id]
            if coordinate is None:
                if reason and "조회 실패" in reason:
                    resolutions[anchor.marker_id] = (None, reason)
                continue
            with connection_factory() as connection:
                if member.marker_id not in inside_seoul(connection, {member.marker_id: coordinate}):
                    continue
            coordinate = {**coordinate, "matched": {
                **coordinate.get("matched", {}),
                "fallback_source_url": url,
                "representative_url": anchor.article["url"],
                "cosine_similarity": float(similarity),
            }}
            replacements[anchor.marker_id] = (member, coordinate)
            break
    return replacements


def cached_group_fallbacks(items, all_items, templates, resolutions, *,
                           cached_coordinate, connection_factory, inside_seoul):
    by_url = {item.article.get("url"): item for item in all_items}
    pending = []
    for anchor in items:
        template = templates.get(anchor.marker_id)
        if not template or resolutions.get(anchor.marker_id, (None, None))[0] is not None:
            continue
        members = {source["url"] for step in template["event"]["steps"] for source in step["sources"]}
        candidates = {}
        for url in sorted(members - {anchor.article.get("url")}):
            item = by_url.get(url)
            if item is not None:
                coordinate = cached_coordinate(item)
                if coordinate is not None:
                    candidates[url] = (item, coordinate)
        if candidates:
            pending.append((anchor, candidates))
    if not pending:
        return {}

    replacements = {}
    with connection_factory() as connection:
        for anchor, candidates in pending:
            # Existing pgvector cosine distance. Missing vectors never trigger embedding.
            ranked = _rank_candidates(connection, anchor, candidates)
            coordinates = {item.marker_id: coordinate for item, coordinate in candidates.values()}
            allowed = inside_seoul(connection, coordinates)
            for url, similarity in ranked:
                if similarity is None or not math.isfinite(similarity):
                    continue
                item, coordinate = candidates[url]
                if item.marker_id not in allowed:
                    continue
                coordinate = {**coordinate, "matched": {
                    **coordinate.get("matched", {}),
                    "fallback_source_url": url,
                    "representative_url": anchor.article["url"],
                    "cosine_similarity": float(similarity),
                }}
                replacements[anchor.marker_id] = (item, coordinate)
                break
    return replacements
