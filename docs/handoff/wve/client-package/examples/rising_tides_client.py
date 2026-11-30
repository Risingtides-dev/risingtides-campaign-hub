"""Rising Tides Campaign API client. Standard library only, Python 3.8+.

    RT_BASE_URL=https://... RT_API_KEY=... python rising_tides_client.py

Prints every campaign and every post as one row per post, ready to load
into your own tracker.
"""
import json
import os
import sys
import urllib.error
import urllib.request


class RisingTides:
    def __init__(self, base_url, api_key, timeout=30):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def _request(self, method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base_url + path, data=data, method=method)
        request.add_header("Authorization", f"Bearer {self.api_key}")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            raw = error.read().decode(errors="replace")
            try:
                message = json.loads(raw).get("error", raw)
            except ValueError:
                message = raw[:200]
            raise RuntimeError(f"{method} {path} failed: {error.code} {message}") from None

    def list_campaigns(self):
        """Every campaign on your account, with headline totals."""
        return self._request("GET", "/api/v1/campaigns")[1]["campaigns"]

    def get_campaign(self, campaign_id):
        """One campaign with totals and every post."""
        return self._request("GET", f"/api/v1/campaigns/{campaign_id}")[1]

    def all_posts(self):
        """Yield one flat row per post across every tracked campaign."""
        for campaign in self.list_campaigns():
            if campaign["tracking"] is None:
                continue
            detail = self.get_campaign(campaign["id"])
            tracking = detail["tracking"] or {}
            for post in tracking.get("posts", []):
                yield {
                    "campaign_id": detail["id"],
                    "artist": detail["artist"],
                    "song": detail["song"],
                    "fetched_at": tracking.get("fetched_at"),
                    "stale_since": tracking.get("stale_since"),
                    **post,
                }


if __name__ == "__main__":
    try:
        client = RisingTides(os.environ["RT_BASE_URL"], os.environ["RT_API_KEY"])
    except KeyError as missing:
        sys.exit(f"Set {missing.args[0]} first.")
    for campaign in client.list_campaigns():
        tracking = campaign["tracking"] or {}
        print(
            f"{campaign['id']}  {campaign['status']:<14}  {campaign['artist']} - {campaign['song']}"
            f"  posts={tracking.get('post_count', 0)}  views={tracking.get('total_views', 0)}"
        )
    for row in client.all_posts():
        print(json.dumps(row))
