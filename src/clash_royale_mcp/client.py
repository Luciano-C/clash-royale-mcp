"""Thin async client for the Clash Royale API (via the RoyaleAPI proxy by default)."""

import os
import time
from typing import Any
from urllib.parse import quote

import httpx

DEFAULT_BASE_URL = "https://proxy.royaleapi.dev/v1"


class ClashRoyaleError(Exception):
    pass


def normalize_tag(tag: str) -> str:
    """'#2pp0jcq8', '2PP0JCQ8' -> '#2PP0JCQ8'. Players often type O for 0."""
    tag = tag.strip().upper().lstrip("#").replace("O", "0")
    return "#" + tag


class ClashRoyaleClient:
    def __init__(self, api_key: str, base_url: str = DEFAULT_BASE_URL):
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            timeout=15,
        )
        self._cache: dict[str, tuple[float, Any]] = {}

    async def _get(self, path: str, ttl: float) -> Any:
        hit = self._cache.get(path)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]

        try:
            resp = await self._http.get(path)
        except httpx.HTTPError as e:
            raise ClashRoyaleError(f"{type(e).__name__} on {path}") from e
        if resp.status_code != 200:
            try:
                body = resp.json()
                detail = f"{body.get('reason')}: {body.get('message')}"
            except ValueError:
                detail = resp.text[:200]
            raise ClashRoyaleError(f"HTTP {resp.status_code} on {path} ({detail})")

        data = resp.json()
        if ttl > 0:
            self._cache[path] = (time.monotonic(), data)
        return data

    async def player(self, tag: str) -> dict:
        return await self._get(f"/players/{quote(normalize_tag(tag))}", ttl=60)

    async def battle_log(self, tag: str, ttl: float = 60) -> list:
        """ttl=0 skips the cache (used for bulk fetches that shouldn't be kept)."""
        return await self._get(f"/players/{quote(normalize_tag(tag))}/battlelog", ttl=ttl)

    async def top_players(self, limit: int = 200) -> list[dict]:
        """Current season's global Path of Legend leaderboard."""
        data = await self._get(f"/locations/global/pathoflegend/players?limit={limit}", ttl=3600)
        return data.get("items", [])

    async def cards(self) -> dict:
        return await self._get("/cards", ttl=24 * 3600)


def client_from_env() -> ClashRoyaleClient:
    api_key = os.environ.get("CLASHROYALE_API_KEY")
    if not api_key:
        raise RuntimeError("CLASHROYALE_API_KEY is not set (put it in .env)")
    return ClashRoyaleClient(api_key, os.environ.get("CLASHROYALE_API_BASE", DEFAULT_BASE_URL))
