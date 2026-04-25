"""Common Sense Media review scraper.

CSM has no public API. We fetch the public review page, parse the JSON-LD
block for typical age range and overall rating, and parse the per-category
rating widgets for granular content scores.
"""

import json
import re

import requests

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.0) AppleWebKit/605.1.15 Safari/605.1.15"

LD_RE = re.compile(r'<script[^>]*application/ld\+json[^>]*>([^<]+)</script>', re.S)
CATEGORY_RE = re.compile(
    r'<button[^>]*content-grid-item-([a-z-]+)[^>]*>(.+?)</button>', re.S
)
CIRCLE_RE = re.compile(r'class="([^"]*icon-circle-solid[^"]*)"')
TEASER_RE = re.compile(r"<p>(.*?)</p>", re.S)


def slugify(title):
    s = re.sub(r"[^\w\s-]", "", title.lower())
    return re.sub(r"\s+", "-", s).strip("-")


def fetch(title):
    """Return CSM review data for a title, or None if no review exists."""
    url = f"https://www.commonsensemedia.org/movie-reviews/{slugify(title)}"
    r = requests.get(url, headers={"User-Agent": UA}, timeout=15)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    html = r.text

    age = overall = summary = None
    m = LD_RE.search(html)
    if m:
        try:
            graph = json.loads(m.group(1)).get("@graph", [])
            review = next((g for g in graph if g.get("@type") == "Review"), None)
            if review:
                age = review.get("typicalAgeRange")
                overall = review.get("reviewRating", {}).get("ratingValue")
                if overall is not None:
                    overall = int(overall)
                summary = review.get("description")
        except (json.JSONDecodeError, ValueError):
            pass

    scores = {}
    for block in CATEGORY_RE.finditer(html):
        cat = block.group(1)
        widget = block.group(2)
        circles = CIRCLE_RE.findall(widget)
        filled = sum(1 for c in circles if "active" in c)
        teaser_m = TEASER_RE.search(widget)
        teaser = re.sub(r"<[^>]+>", "", teaser_m.group(1)).strip() if teaser_m else ""
        scores[cat] = {"score": filled, "teaser": teaser}

    return {"url": url, "age": age, "overall": overall, "summary": summary, "scores": scores}


def parse_age(age_str):
    if not age_str:
        return None
    m = re.match(r"(\d+)", age_str)
    return int(m.group(1)) if m else None
