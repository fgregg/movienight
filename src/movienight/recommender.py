"""Recommendation orchestration: pull taste profile from DB, ask LLM for
candidates, enrich + filter via TMDB and CSM, rank, return top picks."""

import json
import time
import urllib.parse
import uuid

import requests

from . import csm, db, kanopy as kanopy_mod

CANDIDATE_COUNT = 25  # ask LLM for this many; expect ~30-50% to be filtered out


def kanopy_search_url(title):
    return f"https://www.kanopy.com/en/search?query={urllib.parse.quote(title)}"


def build_prompt(top_loved, top_liked, vetoed, seen, on_note, services, audience):
    """Return a prompt that asks Claude for CANDIDATE_COUNT candidate films."""

    def fmt(rows):
        return "\n".join(f"- {r['title']} ({r['year'] or '?'})" for r in rows) or "  (none)"

    excluded_block = "\n".join(
        f"- {r['title']} ({r['year'] or '?'})"
        for r in (vetoed + seen + on_note)
    ) or "  (none)"

    return f"""You are helping pick movies for a family movie night.

AUDIENCE: a {audience['primary_age']}-year-old (primary viewer) and a {audience['secondary_age']}-year-old (co-present, will react to scary content even without following plot).

FILMS WE'VE LOVED (5/5):
{fmt(top_loved)}

FILMS WE'VE LIKED (4/5):
{fmt(top_liked)}

⚠️ EXCLUSION LIST — under no circumstances suggest any of these films, including franchises/sequels/prequels of them. We have already vetoed, seen, or queued them:
{excluded_block}

OUR STREAMING SERVICES: {", ".join(services)}.
We are also willing to rent for $3-5.

Please suggest exactly {CANDIDATE_COUNT} films. Diversity matters — vary across decades, countries, animation/live-action, mainstream/indie. Specifically aim for:

  - 30% near-adjacent: clearly similar in tone or theme to what we've loved
  - 40% widening picks: same general taste but pulled from different traditions (e.g. Studio Ghibli, Cartoon Saloon/GKIDS, Aardman, Laika, Pixar's quieter films, classic live-action family films)
  - 30% genuinely surprising: things we wouldn't think to ask for but that fit the audience

Hard constraints (DO drop a candidate that violates any of these):
  - Age-appropriate for the audience above (no horror, no on-screen death played for shock, no sustained peril a 2yo would find scary)
  - NOT in the exclusion list above
  - Reasonably available on a major US streaming/rental service in 2026

For each candidate, provide a one-sentence reason it fits.

Respond with ONLY a JSON object in this exact shape — no prose, no code fences:
{{"candidates": [{{"title": "...", "year": 2014, "reason": "..."}}, ...]}}
"""


def load_taste_profile(conn):
    def query(stars_filter):
        rows = conn.execute(
            f"""SELECT f.title, f.year FROM films f JOIN ratings r USING(tmdb_id)
            WHERE {stars_filter} ORDER BY r.rated_at DESC""",
        ).fetchall()
        return [dict(r) for r in rows]

    return {
        "loved": query("r.stars = 5"),
        "liked": query("r.stars = 4"),
        "vetoed": query("r.stars = 0"),
        "seen": query("r.stars BETWEEN 1 AND 3"),  # mid-rated counts as seen
    }


def _normalize_title(t):
    import re as _re
    t = t.lower()
    # strip leading articles
    t = _re.sub(r"^(the|a|an)\s+", "", t)
    # strip punctuation
    t = _re.sub(r"[^\w\s]", "", t)
    # collapse whitespace
    return _re.sub(r"\s+", " ", t).strip()


def _kanopy_check(kanopy_client, title, year=None):
    """Return (on_kanopy, video_url). Kanopy search is fuzzy, so we require
    the result title to closely match (normalized substring match)."""
    if not kanopy_client:
        return False, None
    try:
        results = kanopy_client.search(title)
    except kanopy_mod.KanopyError:
        return False, None
    if not isinstance(results, list):
        return False, None
    norm_title = _normalize_title(title)
    for v in results:
        v_title = v.get("title") or ""
        if not v_title:
            continue
        norm_v = _normalize_title(v_title)
        if norm_title == norm_v or (
            len(norm_title) > 4 and (norm_title in norm_v or norm_v in norm_title)
        ):
            video_id = v.get("videoId")
            url = f"https://www.kanopy.com/en/video/{video_id}" if video_id else None
            return True, url
    return False, None


def enrich(tmdb_client, candidate, kanopy_client=None, sleep=0.3):
    """Fetch TMDB + CSM + providers + Kanopy for one LLM candidate."""
    hits = tmdb_client.search(candidate["title"], year=candidate.get("year"), limit=1)
    if not hits:
        return None
    hit = hits[0]
    tmdb_id = hit["id"]
    try:
        keywords = tmdb_client.keywords(tmdb_id)
        providers = tmdb_client.providers(tmdb_id)
    except requests.HTTPError:
        return None
    csm_data = csm.fetch(hit["title"])
    on_kanopy, kanopy_url = _kanopy_check(
        kanopy_client, hit["title"], (hit.get("release_date") or "")[:4]
    )
    time.sleep(sleep)
    return {
        "candidate": candidate,
        "tmdb_id": tmdb_id,
        "title": hit["title"],
        "year": (hit.get("release_date") or "")[:4],
        "overview": hit.get("overview"),
        "keywords": keywords,
        "providers": providers,
        "csm": csm_data,
        "on_kanopy": on_kanopy,
        "kanopy_url": kanopy_url,
    }


def filter_and_rank(enriched, services, audience):
    """Drop unwatchable / age-inappropriate, rank by service availability + age fit.
    Kanopy availability counts as streamable for both filtering and ranking."""
    services_set = set(services)
    kept = []
    for e in enriched:
        if not e:
            continue
        c = e["csm"]
        age = csm.parse_age(c["age"]) if c else None
        if c and age is not None and age > audience["max_age"]:
            continue
        violence = (c["scores"].get("violence", {}).get("score", 0)) if c else 0
        if violence > audience["max_violence"]:
            continue
        flatrate = set(e["providers"]["flatrate"])
        rentable = bool(e["providers"]["rent"])
        on_svc = sorted(flatrate & services_set)
        free_to_stream = bool(on_svc) or e.get("on_kanopy", False)
        if not free_to_stream and not rentable:
            continue
        e["on_our_services"] = on_svc
        e["rentable"] = rentable
        kept.append(e)

    def rank_key(e):
        free_to_stream = bool(e["on_our_services"]) or e.get("on_kanopy", False)
        age = csm.parse_age(e["csm"]["age"]) if e["csm"] and e["csm"]["age"] else 99
        overall = (e["csm"]["overall"] or 0) if e["csm"] else 0
        return (-int(free_to_stream), age, -overall)

    kept.sort(key=rank_key)
    return kept


def cache_film_in_db(conn, e):
    """Persist enrichment results so future runs can read from DB instead of network."""
    db.upsert_film(
        conn,
        e["tmdb_id"],
        e["title"],
        e["year"],
        overview=e["overview"],
        keywords=e["keywords"],
    )
    p = e["providers"]
    conn.execute(
        """INSERT INTO providers (tmdb_id, flatrate, rent) VALUES (?, ?, ?)
           ON CONFLICT(tmdb_id) DO UPDATE SET flatrate=excluded.flatrate,
           rent=excluded.rent, fetched_at=datetime('now')""",
        (e["tmdb_id"], json.dumps(p["flatrate"]), json.dumps(p["rent"])),
    )
    if e["csm"]:
        conn.execute(
            """INSERT INTO csm (tmdb_id, age, overall, scores, summary, url)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(tmdb_id) DO UPDATE SET
                   age=excluded.age, overall=excluded.overall,
                   scores=excluded.scores, summary=excluded.summary,
                   url=excluded.url, fetched_at=datetime('now')""",
            (
                e["tmdb_id"],
                e["csm"]["age"],
                e["csm"]["overall"],
                json.dumps(e["csm"]["scores"]),
                e["csm"]["summary"],
                e["csm"]["url"],
            ),
        )


def record_session(conn, picks):
    session_id = uuid.uuid4().hex[:8]
    for e in picks:
        conn.execute(
            "INSERT INTO recommendations (session_id, tmdb_id) VALUES (?, ?)",
            (session_id, e["tmdb_id"]),
        )
    return session_id


def availability_label(e):
    if e.get("on_kanopy"):
        return "Kanopy"
    if e.get("on_our_services"):
        return ", ".join(e["on_our_services"])
    if e.get("providers", {}).get("rent"):
        return "rent"
    return "unavailable"


def render_checklist_line(e):
    """Format a single line for the Apple Note checklist. Plain text only.

    Includes the CSM URL (when available) so the user can tap-to-open.
    The `[tmdb:N]` tag at the end carries our line identity for `sweep`."""
    c = e["csm"]
    age = (c["age"] if c else "") or ""
    age_str = f"CSM {age}, " if age else ""
    overall = (c["overall"] if c and c["overall"] else "") or ""
    overall_str = f"{overall}/5, " if overall else ""
    avail = availability_label(e)
    overview = (e["overview"] or "").strip().replace("\n", " ")
    if len(overview) > 140:
        overview = overview[:137].rstrip() + "…"
    csm_url = c["url"] if c else ""
    parts = [
        f"{e['title']} ({e['year']}) — {age_str}{overall_str}{avail}.",
        overview,
    ]
    if csm_url:
        parts.append(csm_url)
    parts.append(f"[tmdb:{e['tmdb_id']}]")
    return " ".join(p for p in parts if p)
