import requests

BASE = "https://api.themoviedb.org/3"


class TMDB:
    def __init__(self, bearer):
        self.session = requests.Session()
        self.session.headers.update(
            {"Authorization": f"Bearer {bearer}", "accept": "application/json"}
        )

    def _get(self, path, **params):
        r = self.session.get(f"{BASE}{path}", params=params, timeout=15)
        r.raise_for_status()
        return r.json()

    def search(self, title, year=None, limit=5):
        """Return top candidate matches for a title."""
        params = {"query": title}
        if year:
            params["year"] = year
        results = self._get("/search/movie", **params).get("results", [])
        return results[:limit]

    def details(self, movie_id):
        return self._get(f"/movie/{movie_id}")

    def keywords(self, movie_id):
        return [k["name"] for k in self._get(f"/movie/{movie_id}/keywords")["keywords"]]

    def providers(self, movie_id, region="US"):
        data = self._get(f"/movie/{movie_id}/watch/providers")["results"].get(region, {})
        return {
            "flatrate": [p["provider_name"] for p in data.get("flatrate", [])],
            "rent": [p["provider_name"] for p in data.get("rent", [])],
            "buy": [p["provider_name"] for p in data.get("buy", [])],
        }

    def healthcheck(self):
        """Test the bearer token by making a cheap call."""
        try:
            self._get("/configuration")
            return True
        except requests.HTTPError:
            return False
