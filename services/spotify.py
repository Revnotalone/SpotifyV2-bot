from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import struct
import time
import uuid
from typing import Any

import httpx

from services.matcher import accuracy, normalize_text
from services.models import SearchHit, SearchResult, Track

log = logging.getLogger("spotify")

_SPOTIFY_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_WEB_CLIENT_ID = "d8a5ed958d274c2e8ee717e6a4b0971d"
_CLIENT_VERSION = "1.3.16.2358.g2bca62e75ac0"

# TOTP web player Spotify (open.spotify.com). Versi 61 = aktif saat bot ini dibuat.
_TOTP_VERSION = 61
_TOTP_RAW_SECRET = ',7/*F("rLJ2oxaKL^f+E1xvP@N'

# Persisted query GraphQL operation "searchDesktop" dari web player.
_SEARCH_HASH = "dd4baf2c2759133c5422531bda654eadd8363589991778e0496abb8b9d9a40bc"

_SEARCH_VARIABLES: dict[str, Any] = {
    "searchTerm": "",
    "offset": 0,
    "limit": 10,
    "numberOfTopResults": 5,
    "includeAudiobooks": True,
    "includeArtistHasConcertsField": False,
    "includePreReleases": True,
    "includeAlbumPreReleases": False,
    "includeAuthors": False,
    "includeEpisodeContentRatingsV2": True,
    "isPrefix": None,
    "sectionFilters": ["GENERIC"],
}


class SpotifyError(RuntimeError):
    pass


def _derive_totp_secret(raw: str) -> bytes:
    """Tiru deobfuscation secret TOTP dari bundle web-player Spotify."""
    codes = [ord(ch) ^ ((i % 33) + 9) for i, ch in enumerate(raw)]
    return "".join(str(code) for code in codes).encode("utf-8")


def _totp(secret: bytes, timestamp_s: float, period: int = 30, digits: int = 6) -> str:
    counter = int(timestamp_s) // period
    digest = hmac.new(secret, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return f"{code:0{digits}d}"


_TOTP_SECRET = _derive_totp_secret(_TOTP_RAW_SECRET)


def _extract_embed_entity(html_text: str) -> dict | None:
    for match in re.finditer(r"<script[^>]*>(.*?)</script>", html_text, re.S):
        raw = match.group(1).strip()
        if not raw.startswith("{"):
            continue
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            continue
        node = (
            payload.get("props", {})
            .get("pageProps", {})
            .get("state", {})
            .get("data", {})
            if isinstance(payload, dict)
            else None
        )
        if isinstance(node, dict) and isinstance(node.get("entity"), dict):
            return node["entity"]
    return None


class SpotifyClient:
    """Scraper web player Spotify: token anonim (TOTP) + Pathfinder GraphQL."""

    def __init__(self, proxy: str = "", cache_ttl: int = 600, limit: int = 10):
        self._proxy = proxy or None
        self._cache_ttl = cache_ttl
        self._limit = max(1, min(50, int(limit)))
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=12.0),
            proxy=self._proxy,
            follow_redirects=True,
            headers={
                "User-Agent": _SPOTIFY_UA,
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        self._lock = asyncio.Lock()
        self._access_token = ""
        self._access_exp = 0.0
        self._client_token = ""
        self._client_exp = 0.0
        self._client_id = _WEB_CLIENT_ID
        self._device_id = str(uuid.uuid4())
        self._cache: dict[str, tuple[float, SearchResult]] = {}

    # ------------------------------------------------------------------ tokens
    async def _server_time(self) -> float | None:
        try:
            resp = await self._http.get("https://open.spotify.com/api/server-time", timeout=6.0)
            if resp.status_code == 200:
                value = resp.json().get("serverTime")
                if value:
                    return float(value)
        except Exception as exc:  # noqa: BLE001
            log.debug("server-time gagal: %s", exc)
        return None

    async def _request_access_token(self) -> None:
        now = time.time()
        server_ts = await self._server_time()
        params = {
            "reason": "init",
            "productType": "web-player",
            "totp": _totp(_TOTP_SECRET, now),
            "totpServer": _totp(_TOTP_SECRET, server_ts if server_ts is not None else now),
            "totpVer": str(_TOTP_VERSION),
        }
        headers = {
            "Accept": "application/json",
            "Referer": "https://open.spotify.com/",
            "Origin": "https://open.spotify.com",
        }
        resp = await self._http.get("https://open.spotify.com/api/token", params=params, headers=headers)
        if resp.status_code != 200:
            # Coba sekali lagi dengan server time = waktu lokal.
            params["totp"] = _totp(_TOTP_SECRET, time.time())
            params["totpServer"] = params["totp"]
            resp = await self._http.get("https://open.spotify.com/api/token", params=params, headers=headers)
        if resp.status_code != 200:
            raise SpotifyError(f"token HTTP {resp.status_code}: {resp.text[:140]}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise SpotifyError("respons token bukan JSON") from exc
        token = data.get("accessToken")
        if not token:
            raise SpotifyError(f"accessToken kosong: {str(data)[:140]}")
        self._access_token = token
        self._client_id = data.get("clientId") or _WEB_CLIENT_ID
        exp_ms = float(data.get("accessTokenExpirationTimestampMs") or 0)
        self._access_exp = exp_ms / 1000.0 if exp_ms else time.time() + 1800
        log.info("token Spotify diperbarui (sisa %.0fs)", max(0.0, self._access_exp - time.time()))

    async def _request_client_token(self) -> None:
        payload = {
            "client_data": {
                "client_version": _CLIENT_VERSION,
                "client_id": self._client_id,
                "js_sdk_data": {
                    "device_brand": "unknown",
                    "device_model": "unknown",
                    "os": "windows",
                    "os_version": "NT 10.0",
                    "device_id": self._device_id,
                    "device_type": "computer",
                },
            }
        }
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Referer": "https://open.spotify.com/",
            "Origin": "https://open.spotify.com",
        }
        resp = await self._http.post(
            "https://clienttoken.spotify.com/v1/clienttoken",
            json=payload,
            headers=headers,
        )
        if resp.status_code != 200:
            raise SpotifyError(f"client token HTTP {resp.status_code}: {resp.text[:140]}")
        try:
            granted = resp.json()["granted_token"]
            token = granted["token"]
        except (ValueError, KeyError, TypeError) as exc:
            raise SpotifyError(f"client token tidak valid: {resp.text[:140]}") from exc
        self._client_token = token
        ttl = int(granted.get("expires_after_seconds") or 3600)
        self._client_exp = time.time() + max(60, ttl - 60)
        log.info("client-token Spotify diperbarui (TTL %ss)", ttl)

    async def _ensure_session(self, force: bool = False) -> None:
        now = time.time()
        if (
            not force
            and self._access_token
            and now < self._access_exp
            and self._client_token
            and now < self._client_exp
        ):
            return
        async with self._lock:
            now = time.time()
            if (
                not force
                and self._access_token
                and now < self._access_exp
                and self._client_token
                and now < self._client_exp
            ):
                return
            need_client = force or not self._client_token or now >= self._client_exp
            await self._request_access_token()
            if need_client:
                await self._request_client_token()

    # ------------------------------------------------------------------ search
    async def search(self, query: str, limit: int | None = None) -> SearchResult:
        clean = " ".join(str(query or "").split())
        if not clean:
            raise SpotifyError("kueri kosong")
        limit = max(1, min(50, int(limit or self._limit)))
        cache_key = normalize_text(clean)
        now = time.time()
        cached = self._cache.get(cache_key)
        if cached and cached[0] > now:
            stored = cached[1]
            if len(stored.hits) == limit:
                return SearchResult(query=clean, hits=list(stored.hits), cached=True)

        payload = {
            "variables": {**_SEARCH_VARIABLES, "searchTerm": clean, "limit": limit},
            "operationName": "searchDesktop",
            "extensions": {
                "persistedQuery": {"version": 1, "sha256Hash": _SEARCH_HASH}
            },
        }

        data = await self._post_pathfinder(payload)
        tracks = self._parse_search(data)[:limit]
        hits = [SearchHit(track=t, accuracy=accuracy(clean, t.title, t.artists)) for t in tracks]
        result = SearchResult(query=clean, hits=hits)
        self._cache[cache_key] = (now + self._cache_ttl, result)
        # Buang cache kedaluwarsa bila sudah menumpuk.
        if len(self._cache) > 200:
            self._cache = {k: v for k, v in self._cache.items() if v[0] > now}
        return result

    async def _post_pathfinder(self, payload: dict) -> dict:
        await self._ensure_session()
        last_error = "tidak diketahui"
        for attempt in range(3):
            headers = self._pathfinder_headers()
            try:
                resp = await self._http.post(
                    "https://api-partner.spotify.com/pathfinder/v2/query",
                    json=payload,
                    headers=headers,
                )
            except httpx.HTTPError as exc:
                last_error = f"jaringan: {exc}"
                if attempt < 2:
                    await asyncio.sleep(0.8 * (attempt + 1))
                    continue
                raise SpotifyError(last_error) from exc

            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise SpotifyError("respons Spotify bukan JSON") from exc
                if data.get("errors"):
                    last_error = str(data["errors"])[:160]
                    raise SpotifyError(f"GraphQL error: {last_error}")
                return data

            body = resp.text[:180].replace("\n", " ")
            last_error = f"HTTP {resp.status_code}: {body}"
            if resp.status_code in (401, 403):
                log.warning("Pathfinder %s, refresh token…", resp.status_code)
                await self._ensure_session(force=True)
                continue
            if resp.status_code == 429:
                if attempt < 2:
                    await asyncio.sleep(1.2 * (attempt + 1))
                    continue
                raise SpotifyError("Spotify membatasi permintaan (429). Coba lagi sebentar.")
            raise SpotifyError(last_error)
        raise SpotifyError(last_error)

    def _pathfinder_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._access_token}",
            "client-token": self._client_token,
            "app-platform": "WebPlayer",
            "spotify-app-version": _CLIENT_VERSION,
            "Accept": "application/json",
            "Content-Type": "application/json;charset=UTF-8",
            "Origin": "https://open.spotify.com",
            "Referer": "https://open.spotify.com/",
            "User-Agent": _SPOTIFY_UA,
        }

    @staticmethod
    def _parse_search(payload: dict) -> list[Track]:
        search = (payload.get("data") or {}).get("searchV2") or {}
        tracks_block = search.get("tracksV2") or {}
        items = tracks_block.get("items") or []
        tracks: list[Track] = []
        for wrapper in items:
            data = ((wrapper or {}).get("item") or {}).get("data") or {}
            track = SpotifyClient._parse_track_data(data)
            if track:
                tracks.append(track)
        return tracks

    @staticmethod
    def _parse_track_data(data: dict) -> Track | None:
        if not isinstance(data, dict):
            return None
        track_id = data.get("id")
        if not track_id:
            uri = data.get("uri") or ""
            if uri.startswith("spotify:track:"):
                track_id = uri.split(":")[-1]
        if not track_id:
            return None
        title = data.get("name") or ""
        if not title:
            return None
        artists = []
        for artist in ((data.get("artists") or {}).get("items") or []):
            name = ((artist or {}).get("profile") or {}).get("name")
            if name:
                artists.append(name)
        album = data.get("albumOfTrack") or {}
        cover = ""
        sources = ((album.get("coverArt") or {}).get("sources") or [])
        if sources:
            best = max(
                sources,
                key=lambda s: (int((s or {}).get("width") or 0) * int((s or {}).get("height") or 0)),
            )
            cover = (best or {}).get("url") or ""
        duration_ms = int(((data.get("duration") or {}).get("totalMilliseconds")) or 0)
        rating = str(((data.get("contentRating") or {}).get("label")) or "").upper()
        explicit = rating in ("EXPLICIT", "EXPLICIT_CONTENT")
        return Track(
            id=str(track_id),
            title=str(title),
            artists=", ".join(artists) or "Unknown Artist",
            album=str(album.get("name") or ""),
            cover_url=cover,
            duration_ms=duration_ms,
            url=f"https://open.spotify.com/track/{track_id}",
            explicit=explicit,
        )

    # ------------------------------------------------------------- embed page
    async def fetch_embed(self, track_id: str) -> tuple[Track | None, str | None]:
        """Ambil metadata + URL preview MP3 dari halaman embed track Spotify."""
        try:
            resp = await self._http.get(
                f"https://open.spotify.com/embed/track/{track_id}",
                headers={"Referer": "https://open.spotify.com/", "Accept": "text/html"},
            )
        except httpx.HTTPError as exc:
            log.warning("embed fetch gagal: %s", exc)
            return None, None
        if resp.status_code != 200:
            return None, None
        entity = _extract_embed_entity(resp.text)
        if not entity:
            return None, None

        preview_url = ((entity.get("audioPreview") or {}).get("url")) or None
        artists = ", ".join(
            a.get("name", "") for a in (entity.get("artists") or []) if a.get("name")
        )
        cover = ""
        images = ((entity.get("visualIdentity") or {}).get("image") or [])
        if images:
            best = max(
                images,
                key=lambda im: (int((im or {}).get("width") or 0) * int((im or {}).get("height") or 0)),
            )
            cover = (best or {}).get("url") or ""
        duration_raw = entity.get("duration") or 0
        duration_ms = int(duration_raw / 1000) if 0 < duration_raw < 100000 else int(duration_raw)
        track = Track(
            id=str(entity.get("id") or track_id),
            title=str(entity.get("name") or entity.get("title") or ""),
            artists=artists or "Unknown Artist",
            album=str(entity.get("album") or ""),
            cover_url=cover,
            duration_ms=duration_ms,
            url=f"https://open.spotify.com/track/{track_id}",
            explicit=bool(entity.get("isExplicit")),
        )
        if not track.title:
            return None, preview_url
        return track, preview_url

    async def fetch_preview_url(self, track_id: str) -> str | None:
        _track, preview = await self.fetch_embed(track_id)
        return preview

    async def close(self) -> None:
        await self._http.aclose()
