from __future__ import annotations

"""Fallback unduhan audio penuh lewat scraper link Spotify (Spotimate).

Alur (tanpa API key):
  1. GET  https://spotimate.app/en1                      -> cookie sesi
  2. POST /api/userverify (url=...)                      -> token verifikasi
  3. POST /action         (multipart url + cftoken)      -> form lagu (data/base/token)
  4. POST /action/track   (multipart data/base/token)    -> link unduhan dl.spotimate.app
  5. GET  link unduhan                                   -> MP3 penuh

Dipakai sebagai fallback setelah YouTube/SoundCloud gagal (mis. hanya ada teaser
30 detik atau kena bot-check). Tidak bergantung pada browser/Playwright.
"""

import base64
import html as html_lib
import json
import logging
import re
import urllib.parse
from pathlib import Path

import httpx

from services.matcher import candidate_score, duration_ok

log = logging.getLogger("linkdownloader")

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
_BASE = "https://spotimate.app"
_SPOTIFY_TRACK = "https://open.spotify.com/track/{}"
_INPUT_RE = {
    name: re.compile(
        r'name=["\']' + name + r'["\'][^>]*value=["\']([^"\']+)["\']', re.S
    )
    for name in ("data", "base", "token")
}
_LINK_RE = re.compile(r'href=["\'](https://dl\.spotimate\.app/[^"\']+)["\']')


class LinkDownloadError(RuntimeError):
    pass


def _multipart(fields: dict[str, str], boundary: str) -> bytes:
    chunks: list[str] = []
    for key, value in fields.items():
        chunks.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
            f"{value}\r\n"
        )
    chunks.append(f"--{boundary}--\r\n")
    return "".join(chunks).encode("utf-8")


def _decode_data(value: str) -> dict:
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4))
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _first_input(fragment: str, name: str) -> str:
    match = _INPUT_RE[name].search(fragment)
    return html_lib.unescape(match.group(1)) if match else ""


def _probe_duration(path: Path) -> float | None:
    try:
        import subprocess

        from services.downloader import _ffmpeg_exe

        exe = _ffmpeg_exe()
        if not exe:
            return None
        proc = subprocess.run(
            [exe, "-hide_banner", "-i", str(path)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        match = re.search(
            r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr or ""
        )
        if not match:
            return None
        hours, minutes, seconds = match.groups()
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except Exception:  # noqa: BLE001
        return None


class LinkDownloader:
    """Scraper link Spotify -> file audio penuh (Spotimate)."""

    def __init__(
        self,
        proxy: str = "",
        max_audio_mb: float = 48,
        timeout: float = 120.0,
    ):
        self.proxy = proxy or None
        self.max_bytes = int(max_audio_mb * 1024 * 1024)
        self.timeout = float(timeout)

    def _client(self, timeout: float | None = None) -> httpx.Client:
        return httpx.Client(
            timeout=httpx.Timeout(timeout or self.timeout, connect=15.0),
            follow_redirects=True,
            headers={
                "User-Agent": _UA,
                "Accept-Language": "en-US,en;q=0.9",
            },
            proxy=self.proxy,
        )

    # ------------------------------------------------------------------ public
    def download_sync(
        self,
        track,
        job_dir: Path,
        progress: dict,
        note=None,
    ) -> tuple[Path, float] | None:
        """Cari audio penuh lewat Spotimate. Return (path, durasi) atau None."""
        progress.update(
            {
                "stage": "link",
                "percent": 0.0,
                "source": "mencari lewat link Spotify…",
            }
        )
        try:
            with self._client() as client:
                # 1) token verifikasi
                try:
                    client.get(f"{_BASE}/en1", timeout=20.0)
                except Exception as exc:  # noqa: BLE001
                    log.debug("spotimate warmup gagal: %s", exc)
                token = self._verify(client, _SPOTIFY_TRACK.format(track.id))
                if not token:
                    token = self._verify(
                        client, f"{track.title} {track.artists}".strip()
                    )
                if not token:
                    if note:
                        note("Link Spotify: verifikasi situs gagal")
                    return None

                # 2) cari form lagu: coba URL track dulu, lalu kueri teks
                candidates = [_SPOTIFY_TRACK.format(track.id)]
                text_query = f"{track.title} {track.artists}".strip()
                if text_query:
                    candidates.append(text_query)

                form = None
                for query in candidates:
                    form = self._song_form(client, query, token, track)
                    if form:
                        break
                if not form:
                    if note:
                        note("Link Spotify: lagu tidak ditemukan di sumber")
                    return None

                # 3) minta link unduhan
                progress.update(
                    {
                        "stage": "link",
                        "percent": 30.0,
                        "source": "menyiapkan audio dari link Spotify…",
                    }
                )
                links = self._track_links(client, form)
                if not links:
                    if note:
                        note("Link Spotify: link unduhan tidak muncul")
                    return None

                # 4) unduh file audio (lewati cover/gambar)
                for idx, link in enumerate(links[:4]):
                    path = self._download_file(client, link, job_dir, idx, progress)
                    if not path:
                        continue
                    size = path.stat().st_size
                    if size < 5000 or size > self.max_bytes:
                        path.unlink(missing_ok=True)
                        continue
                    duration = _probe_duration(path)
                    if duration and not duration_ok(track.duration_s, duration):
                        log.warning(
                            "link Spotify: durasi salah %.0fs (target %.0fs)",
                            duration,
                            track.duration_s or 0,
                        )
                        if note:
                            note("Link Spotify: durasi audio tidak cocok")
                        path.unlink(missing_ok=True)
                        continue
                    progress.update({"stage": "ready", "percent": 100.0})
                    return path, float(duration or track.duration_s or 0)

                if note:
                    note("Link Spotify: file audio gagal diunduh")
                return None
        except Exception as exc:  # noqa: BLE001
            log.warning("link downloader gagal: %s", exc)
            if note:
                note("Link Spotify: sumber sedang tidak bisa diakses")
            return None

    # ---------------------------------------------------------------- internal
    def _verify(self, client: httpx.Client, query: str) -> str:
        try:
            resp = client.post(
                f"{_BASE}/api/userverify",
                content=("url=" + urllib.parse.quote_plus(query)).encode(),
                headers={
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": f"{_BASE}/en1",
                    "Origin": _BASE,
                },
                timeout=20.0,
            )
            data = resp.json()
            if isinstance(data, dict) and data.get("token"):
                return str(data["token"])
        except Exception as exc:  # noqa: BLE001
            log.debug("spotimate userverify gagal: %s", exc)
        return ""

    def _song_form(
        self, client: httpx.Client, query: str, token: str, track
    ) -> dict | None:
        boundary = "----SpotimateBoundaryIssueNonce"
        body = _multipart({"url": query, "cftoken": token}, boundary)
        try:
            resp = client.post(
                f"{_BASE}/action",
                content=body,
                headers={
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                    "Referer": f"{_BASE}/en1",
                    "Origin": _BASE,
                },
                timeout=45.0,
            )
            payload = resp.json()
        except Exception as exc:  # noqa: BLE001
            log.warning("spotimate /action gagal: %s", exc)
            return None
        if not isinstance(payload, dict) or payload.get("success") is False:
            log.info("spotimate /action menolak: %s", payload)
            return None
        page = str(payload.get("html") or "")
        if not page:
            return None

        best: tuple[float, dict] | None = None
        for fragment in re.findall(r"<form\b.*?</form>", page, re.S):
            data = _first_input(fragment, "data")
            base = _first_input(fragment, "base")
            form_token = _first_input(fragment, "token")
            if not data or not form_token:
                continue
            info = _decode_data(data)
            title = str(info.get("name") or info.get("title") or "")
            artist = str(info.get("artist") or "")
            if not title:
                continue
            # Form untuk playlist/album bisa berisi banyak lagu; pilih yang cocok.
            tid = str(info.get("tid") or "")
            score = candidate_score(
                track.title,
                track.artists,
                track.duration_s,
                f"{title} {artist}".strip(),
                None,
            )
            if tid and tid == track.id:
                score += 5.0
            duration_text = str(info.get("duration") or "")
            match = re.fullmatch(r"(\d+):(\d+)", duration_text)
            if match:
                dur = int(match.group(1)) * 60 + int(match.group(2))
                if duration_ok(track.duration_s, dur):
                    score += 1.0
                else:
                    score -= 3.0
            if best is None or score > best[0]:
                best = (
                    score,
                    {
                        "data": data,
                        "base": base or query,
                        "token": form_token,
                        "title": title,
                        "artist": artist,
                    },
                )
        if best is None:
            return None
        log.info(
            "link Spotify kandidat %.2f: %s — %s",
            best[0],
            best[1].get("title"),
            best[1].get("artist"),
        )
        return best[1]

    def _track_links(self, client: httpx.Client, form: dict) -> list[str]:
        boundary = "----SpotimateBoundaryTrackDownload"
        body = _multipart(
            {
                "data": form["data"],
                "base": form["base"],
                "token": form["token"],
            },
            boundary,
        )
        try:
            resp = client.post(
                f"{_BASE}/action/track",
                content=body,
                headers={
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                    "Referer": f"{_BASE}/en1",
                    "Origin": _BASE,
                },
                timeout=60.0,
            )
            payload = resp.json()
        except Exception as exc:  # noqa: BLE001
            log.warning("spotimate /action/track gagal: %s", exc)
            return []
        if not isinstance(payload, dict) or payload.get("error"):
            log.info("spotimate /action/track error: %s", str(payload)[:200])
            return []
        page = str(payload.get("data") or payload.get("html") or "")
        links = [
            html_lib.unescape(link)
            for link in _LINK_RE.findall(page)
        ]
        # Deduplikasi sambil mempertahankan urutan.
        return list(dict.fromkeys(links))

    def _download_file(
        self,
        client: httpx.Client,
        url: str,
        job_dir: Path,
        idx: int,
        progress: dict,
    ) -> Path | None:
        try:
            with client.stream(
                "GET",
                url,
                headers={"Referer": f"{_BASE}/en1"},
                timeout=httpx.Timeout(120.0, connect=15.0),
            ) as resp:
                if resp.status_code != 200:
                    return None
                ctype = (resp.headers.get("content-type") or "").lower()
                if not (
                    ctype.startswith("audio/")
                    or "octet-stream" in ctype
                    or "mpeg" in ctype
                ):
                    return None
                if "mpeg" in ctype or "mp3" in ctype:
                    suffix = ".mp3"
                elif "mp4" in ctype or "m4a" in ctype or "aac" in ctype:
                    suffix = ".m4a"
                else:
                    disposition = resp.headers.get("content-disposition") or ""
                    ext_match = re.search(r"\.(mp3|m4a|aac|wav|ogg)", disposition, re.I)
                    suffix = f".{ext_match.group(1).lower()}" if ext_match else ".mp3"
                dest = job_dir / f"link_spotimate_{idx}{suffix}"
                total = int(resp.headers.get("content-length") or 0)
                got = 0
                with open(dest, "wb") as fh:
                    for chunk in resp.iter_bytes(64 * 1024):
                        if not chunk:
                            continue
                        fh.write(chunk)
                        got += len(chunk)
                        if got > self.max_bytes:
                            fh.close()
                            dest.unlink(missing_ok=True)
                            return None
                        if total:
                            progress["percent"] = max(
                                0.0, min(95.0, got / total * 95.0)
                            )
                if dest.exists() and dest.stat().st_size > 5000:
                    progress["source"] = "Spotify link · Spotimate"
                    return dest
                dest.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001
            log.debug("unduh file link Spotify gagal: %s", exc)
        return None
