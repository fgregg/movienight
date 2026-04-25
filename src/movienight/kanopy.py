"""Kanopy KAPI client.

Kanopy has no public API. Endpoints reverse-engineered from the SPA bundle
(see https://github.com/3052/rosso/tree/main/kanopy for prior art). The KAPI
requires email/password to log in, returns a JWT, and gates per-library
catalogue access via membership records.

Catalog scope: search results are filtered by your library's subscription
(domainId + webshopId from the membership). So this checks whether a film
is available *to you* through *your library*, not just whether it exists
on Kanopy globally.
"""

import requests

BASE = "https://www.kanopy.com/kapi"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.0) AppleWebKit/605.1.15 Safari/605.1.15"
# X-Version must match the SPA's pattern `web/<env>/<version>/<build>`. A bare
# integer gets rejected with a generic 400. Bump if Kanopy starts requiring
# a newer SPA version.
X_VERSION = "web/prod/1.86.0/2026-04-15-13-04-58"


class KanopyError(Exception):
    pass


class KanopyClient:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": UA,
            "X-Version": X_VERSION,
            "Origin": "https://www.kanopy.com",
            "Referer": "https://www.kanopy.com/",
            "Accept": "application/json",
        })
        self.jwt = None
        self.user_id = None
        self.visitor_id = None
        self.webshop_id = None
        self.domain_id = None  # set after picking a membership

    def login(self, email, password):
        """Authenticate and store JWT + user info on the client."""
        r = self.session.post(
            f"{BASE}/login",
            json={
                "credentialType": "email",
                "emailUser": {"email": email, "password": password},
            },
            timeout=15,
        )
        if r.status_code != 200:
            raise KanopyError(f"login failed: {r.status_code} {r.text[:200]}")
        data = r.json()
        self.jwt = data.get("jwt")
        self.user_id = data.get("userId")
        self.visitor_id = data.get("visitorId")
        self.webshop_id = data.get("webshopId")
        if not self.jwt:
            raise KanopyError("login succeeded but no JWT in response")
        self.session.headers["authorization"] = f"Bearer {self.jwt}"
        return data

    def resolve_library(self, subpath):
        """Look up a library by its kanopy.com URL subpath (e.g. "umich") and
        stash its domainId + webshopId. Works without authentication."""
        r = self.session.get(
            f"{BASE}/institutions/alias/{subpath}", timeout=15
        )
        if r.status_code != 200:
            raise KanopyError(
                f"library lookup failed: {r.status_code} {r.text[:200]}"
            )
        data = r.json()
        self.domain_id = data.get("domainId")
        # webshopId may be `wid` in the institution payload
        if data.get("wid") is not None:
            self.webshop_id = data["wid"]
        return data

    def memberships(self):
        """Return list of library memberships for the logged-in user."""
        if self.jwt is None:
            raise KanopyError("not logged in")
        params = {"userId": self.user_id}
        if self.visitor_id:
            params["visitorId"] = self.visitor_id
        r = self.session.get(f"{BASE}/memberships", params=params, timeout=15)
        if r.status_code != 200:
            raise KanopyError(f"memberships failed: {r.status_code} {r.text[:300]}")
        data = r.json()
        # Could be {"list": [...]} or just [...]
        if isinstance(data, list):
            return data
        for key in ("list", "memberships", "data"):
            if key in data and isinstance(data[key], list):
                return data[key]
        return []

    def use_default_membership(self):
        """Pick the user's default membership (or first available) and stash
        the domainId. Required before search."""
        memberships = self.memberships()
        if not memberships:
            raise KanopyError("no library memberships on this account")
        default = next((m for m in memberships if m.get("isDefault")), memberships[0])
        self.domain_id = default["domainId"]
        return default

    def search(self, query, kids_only=False, per_page=40):
        """Search the catalogue available to your library. Returns a list of
        video dicts (title, videoId, ...).

        `rfp=exclude` is required to get title-match results; without it the
        endpoint returns popular/related fallback content. `isKids` and `page=0`
        also need to be set explicitly — the SPA passes them all."""
        if self.jwt is None:
            raise KanopyError("not logged in")
        params = {
            "query": query,
            "sort": "relevance",
            "rfp": "exclude",
            "isKids": "true" if kids_only else "false",
            "page": 0,
            "perPage": per_page,
        }
        if self.domain_id is not None:
            # When we have a library domainId, omit webshopId — sending the
            # consumer webshopId alongside a library domainId causes Kanopy to
            # ignore the query.
            params["domainId"] = self.domain_id
        elif self.webshop_id is not None:
            params["webshopId"] = self.webshop_id
        r = self.session.get(f"{BASE}/search/videos", params=params, timeout=15)
        if r.status_code != 200:
            raise KanopyError(f"search failed: {r.status_code} {r.text[:200]}")
        data = r.json()
        # Response shape varies; try common containers.
        for key in ("videos", "items", "data", "list", "results"):
            if key in data and isinstance(data[key], list):
                return data[key]
        # Fallback: return the raw payload for inspection
        return data
