"""A small Confluence Cloud REST v2 client: just what Doc-Bot needs."""

from __future__ import annotations

import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlparse

import requests

STATE_PROPERTY = "docbot-state"
OUTDATED_LABEL = "docbot-outdated"
_IDEMPOTENT = {"GET", "PUT", "DELETE"}


class ConfluenceError(RuntimeError):
    pass


def _retry_after_seconds(value: str | None, default: float) -> float:
    """Parse a Retry-After header, which is either a number of seconds or an HTTP date."""
    if not value:
        return default
    if value.strip().isdecimal():
        return float(value)
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except ValueError:
        return default


@dataclass
class Page:
    id: str
    title: str
    version: int
    url: str = ""


class Confluence:
    def __init__(
        self,
        base_url: str,
        email: str,
        api_token: str,
        session: requests.Session | None = None,
        max_retries: int = 4,
        backoff: float = 2.0,
    ):
        self.api = base_url.rstrip("/") + "/wiki/api/v2"
        self.api_v1 = base_url.rstrip("/") + "/wiki/rest/api"
        self.site = base_url.rstrip("/") + "/wiki"
        self.s = session or requests.Session()
        self.s.auth = (email, api_token)
        self.s.headers.update({"Accept": "application/json", "Content-Type": "application/json"})
        self.max_retries = max_retries
        self.backoff = backoff

    # -- HTTP ---------------------------------------------------------------

    def _request(self, method: str, path: str, v1: bool = False, **kwargs) -> dict:
        url = (self.api_v1 if v1 else self.api) + path
        for attempt in range(self.max_retries + 1):
            try:
                r = self.s.request(method, url, timeout=60, **kwargs)
            except (requests.ConnectionError, requests.Timeout) as e:
                # A dropped POST might have gone through, so it isn't safe to send again.
                if method in _IDEMPOTENT and attempt < self.max_retries:
                    time.sleep(min(self.backoff * 2**attempt, 60))
                    continue
                raise ConfluenceError(f"{method} {path} could not reach Confluence: {e}") from e
            # A 429 was never processed, so it is safe to retry any method. A 5xx on a
            # POST might have created the page, so only idempotent calls retry on 5xx.
            retryable = r.status_code == 429 or (r.status_code >= 500 and method in _IDEMPOTENT)
            if retryable and attempt < self.max_retries:
                wait = _retry_after_seconds(r.headers.get("Retry-After"), self.backoff * 2**attempt)
                time.sleep(min(wait, 60))
                continue
            if r.status_code >= 400:
                raise ConfluenceError(
                    f"{method} {path} failed with {r.status_code}: {r.text[:500]}"
                )
            return r.json() if r.content else {}
        raise ConfluenceError(f"{method} {path} failed after {self.max_retries} retries")

    def _page(self, data: dict) -> Page:
        webui = (data.get("_links") or {}).get("webui", "")
        return Page(
            id=str(data["id"]),
            title=data["title"],
            version=int((data.get("version") or {}).get("number", 1)),
            url=self.site + webui if webui else "",
        )

    # -- Spaces and pages ---------------------------------------------------

    def space(self, key: str) -> tuple[str, str]:
        """Return (space id, homepage id) for a space key."""
        data = self._request("GET", "/spaces", params={"keys": key, "limit": 1})
        results = data.get("results") or []
        if not results:
            raise ConfluenceError(
                f"Space '{key}' not found, or the API token's account can't see it"
            )
        return str(results[0]["id"]), str(results[0].get("homepageId") or "")

    def find_page(self, space_id: str, title: str) -> Page | None:
        data = self._request(
            "GET",
            "/pages",
            params={"space-id": space_id, "title": title, "status": "current", "limit": 5},
        )
        for p in data.get("results") or []:
            if p.get("title") == title:
                return self._page(p)
        return None

    def create_page(self, space_id: str, parent_id: str, title: str, body: str) -> Page:
        payload = {
            "spaceId": space_id,
            "status": "current",
            "title": title,
            "body": {"representation": "storage", "value": body},
        }
        if parent_id:
            payload["parentId"] = parent_id
        return self._page(self._request("POST", "/pages", json=payload))

    def update_page(self, page: Page, body: str, message: str) -> Page:
        payload = {
            "id": page.id,
            "status": "current",
            "title": page.title,
            "body": {"representation": "storage", "value": body},
            "version": {"number": page.version + 1, "message": message},
        }
        return self._page(self._request("PUT", f"/pages/{page.id}", json=payload))

    def child_pages(self, page_id: str) -> list[Page]:
        """Every current page directly under `page_id`, following pagination."""
        pages: list[Page] = []
        params: dict = {"limit": 250}
        while True:
            data = self._request("GET", f"/pages/{page_id}/children", params=params)
            pages.extend(self._page(p) for p in data.get("results") or [])
            nxt = (data.get("_links") or {}).get("next") or ""
            cursor = parse_qs(urlparse(nxt).query).get("cursor", [""])[0]
            if not cursor:
                return pages
            params = {"limit": 250, "cursor": cursor}

    def add_label(self, page_id: str, name: str) -> None:
        """Label a page. Adding a label that is already there is harmless."""
        self._request(
            "POST",
            f"/content/{page_id}/label",
            v1=True,
            json=[{"prefix": "global", "name": name}],
        )

    def remove_label(self, page_id: str, name: str) -> None:
        try:
            self._request("DELETE", f"/content/{page_id}/label", v1=True, params={"name": name})
        except ConfluenceError as e:
            if " 404:" not in str(e):  # already gone is fine
                raise

    def upsert_page(
        self, space_id: str, parent_id: str, title: str, body: str, message: str
    ) -> tuple[Page, bool]:
        """Create the page or update it in place. Returns (page, created)."""
        existing = self.find_page(space_id, title)
        if existing:
            return self.update_page(existing, body, message), False
        return self.create_page(space_id, parent_id, title, body), True

    # -- Doc-Bot state (content hash + summary) stored as a page property ---

    def _state_prop(self, page_id: str) -> dict | None:
        data = self._request("GET", f"/pages/{page_id}/properties", params={"key": STATE_PROPERTY})
        results = data.get("results") or []
        return results[0] if results else None

    def get_state(self, page_id: str) -> dict:
        prop = self._state_prop(page_id)
        value = prop.get("value") if prop else None
        return value if isinstance(value, dict) else {}

    def set_state(self, page_id: str, state: dict) -> None:
        prop = self._state_prop(page_id)
        if prop is None:
            self._request(
                "POST", f"/pages/{page_id}/properties", json={"key": STATE_PROPERTY, "value": state}
            )
            return
        self._request(
            "PUT",
            f"/pages/{page_id}/properties/{prop['id']}",
            json={
                "key": STATE_PROPERTY,
                "value": state,
                "version": {"number": int(prop["version"]["number"]) + 1},
            },
        )
