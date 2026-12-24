from __future__ import annotations

import asyncio
import io
import logging
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from services.linkdownloader import LinkDownloader
from services.matcher import candidate_score, duration_ok, normalize_text
from services.models import Track
from services.spotify import SpotifyClient

log = logging.getLogger("downloader")

_DL_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]+")
_GOOD_SUFFIXES = {".m4a", ".mp3", ".aac"}
_SPLIT_ARTISTS = re.compile(r"\s*(?:,|&|;|/|\bfeat\.?\b|\bft\.?\b|\bwith\b)\s*", re.I)

_INVIDIOUS_SEEDS = (
    "https://yt.chocolatemoo53.com",
    "https://inv.nadeko.net",
    "https://yewtu.be",
    "https://invidious.nerdvpn.de",
)


class DownloadError(RuntimeError):
    pass


@dataclass(slots=True)
class DownloadResult:
    path: Path
    mode: str  # "full" atau "preview"
    source: str
    duration_s: float
    size_bytes: int


class _NullLogger:
    def debug(self, *_args, **_kwargs):
        pass

    info = warning = error = debug


def _primary_artist(artists: str) -> str:
    parts = [p.strip() for p in _SPLIT_ARTISTS.split(artists or "") if p.strip()]
    return parts[0] if parts else (artists or "").strip()


def _build_queries(track: Track, *, include_title_only: bool = True) -> list[str]:
    """Beberapa variasi kueri; kueri terlalu panjang (semua artis + koma) sering
    membuat SoundCloud/YouTube mengembalikan teaser 30 detik atau nol hasil."""
    title = track.title.strip()
    artists = track.artists.strip()
    primary = _primary_artist(artists)
    raw = [
        f"{title} {primary}".strip(),
        f"{title} {artists}".strip(),
        f"{primary} {title}".strip() if primary else "",
    ]
    if include_title_only:
        raw.append(title)
    seen: set[str] = set()
    queries: list[str] = []
    for q in raw:
        clean = " ".join(q.split())
        key = normalize_text(clean)
        if not clean or not key or key in seen:
            continue
        seen.add(key)
        queries.append(clean)
    return queries or [title]


def _parse_browser_spec(value: str):
    """Ubah 'chrome' / 'chrome:Profile 1' menjadi tuple yt-dlp."""
    value = (value or "").strip()
    if not value:
        return None
    parts = [p.strip() for p in value.split(":")]
    browser = parts[0].lower()
    profile = parts[1] if len(parts) > 1 and parts[1] else None
    return (browser, profile, None, None)


class AudioDownloader:
    """Unduh audio penuh (YouTube -> SoundCloud -> Invidious) + preview manual."""

    def __init__(
        self,
        temp_dir: Path,
        proxy: str = "",
        max_audio_mb: float = 48,
        timeout: int = 180,
        spotify: SpotifyClient | None = None,
        allow_preview: bool = False,
        cookies_file: Path | str | None = None,
        cookies_from_browser: str = "",
        invidious_fallback: bool = True,
    ):
        self.temp_dir = Path(temp_dir)
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.proxy = proxy or None
        self.max_bytes = int(max_audio_mb * 1024 * 1024)
        self.timeout = int(timeout)
        self.spotify = spotify
        self.allow_preview = bool(allow_preview)
        self.cookies_file = Path(cookies_file) if cookies_file else None
        self.cookies_from_browser = _parse_browser_spec(cookies_from_browser)
        self.invidious_fallback = bool(invidious_fallback)
        self.link_downloader = LinkDownloader(
            proxy=self.proxy,
            max_audio_mb=max_audio_mb,
            timeout=max(60.0, float(timeout)),
        )
        self._invidious_cache: tuple[float, list[str]] = (0.0, [])
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(20.0, connect=10.0),
            proxy=self.proxy,
            follow_redirects=True,
            headers={"User-Agent": _DL_UA},
        )

    # ------------------------------------------------------------------ public
    async def download(
        self,
        track: Track,
        progress: dict,
        allow_preview: bool | None = None,
    ) -> DownloadResult:
        job_dir = Path(tempfile.mkdtemp(prefix="track_", dir=str(self.temp_dir)))
        progress.setdefault("errors", [])
        progress["errors"] = []
        try:
            progress.update({"stage": "search", "percent": 0.0, "source": ""})
            full = None
            try:
                full = await asyncio.wait_for(
                    asyncio.to_thread(self._try_full_sync, track, job_dir, progress),
                    timeout=self.timeout,
                )
            except asyncio.TimeoutError:
                self._note(progress, "waktu habis saat mencari audio penuh")
                log.warning("unduhan penuh melewati timeout %ss", self.timeout)
            if full:
                return full

            use_preview = self.allow_preview if allow_preview is None else allow_preview
            if use_preview:
                preview = await self._run_preview(track, job_dir, progress)
                if preview:
                    return preview
            raise DownloadError(self._reason_text(progress))
        except Exception:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise

    async def download_preview(self, track: Track, progress: dict) -> DownloadResult:
        """Preview resmi 30 detik saja (dipanggil manual oleh pengguna)."""
        job_dir = Path(tempfile.mkdtemp(prefix="track_", dir=str(self.temp_dir)))
        progress.setdefault("errors", [])
        progress["errors"] = []
        try:
            progress.update({"stage": "preview", "percent": 0.0, "source": ""})
            preview = await self._run_preview(track, job_dir, progress)
            if preview:
                return preview
            raise DownloadError(self._reason_text(progress))
        except Exception:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise

    async def _run_preview(
        self, track: Track, job_dir: Path, progress: dict
    ) -> DownloadResult | None:
        progress.update({"stage": "preview", "percent": 0.0, "source": ""})
        spotify_preview = None
        if self.spotify is not None:
            try:
                spotify_preview = await asyncio.wait_for(
                    self.spotify.fetch_preview_url(track.id), timeout=15.0
                )
            except Exception as exc:  # noqa: BLE001
                log.debug("preview Spotify gagal: %s", exc)
        try:
            preview = await asyncio.wait_for(
                asyncio.to_thread(
                    self._try_preview_sync, track, job_dir, progress, spotify_preview
                ),
                timeout=90.0,
            )
        except asyncio.TimeoutError:
            self._note(progress, "preview timeout")
            preview = None
        if not preview:
            self._note(progress, "preview resmi juga gagal diunduh")
        return preview

    def cleanup(self, path: Path | None) -> None:
        if not path:
            return
        try:
            parent = Path(path).resolve().parent
            root = self.temp_dir.resolve()
            if parent != root and root in parent.parents and parent.name.startswith("track_"):
                shutil.rmtree(parent, ignore_errors=True)
        except OSError:
            pass

    async def make_thumbnail(self, track: Track) -> bytes | None:
        if not track.cover_url:
            return None
        try:
            resp = await self._http.get(track.cover_url, timeout=15.0)
            if resp.status_code != 200 or len(resp.content) < 800:
                return None
            return await asyncio.to_thread(_to_thumbnail, resp.content)
        except Exception as exc:  # noqa: BLE001
            log.debug("thumbnail gagal: %s", exc)
            return None

    async def close(self) -> None:
        await self._http.aclose()

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def _note(progress: dict, message: str) -> None:
        errors = progress.setdefault("errors", [])
        if message and message not in errors:
            errors.append(message)

    @staticmethod
    def _reason_text(progress: dict) -> str:
        reasons = [str(r) for r in (progress.get("errors") or []) if r]
        if not reasons:
            return "semua sumber audio penuh gagal"
        return "; ".join(reasons[:4])

    # ------------------------------------------------------------------- full
    def _yt_dlp_opts(self, **extra):
        opts = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "noplaylist": True,
            "cachedir": False,
            "logger": _NullLogger(),
            "socket_timeout": 15,
            "retries": 2,
            "fragment_retries": 2,
            "http_headers": {"User-Agent": _DL_UA},
        }
        if self.proxy:
            opts["proxy"] = self.proxy
        if self.cookies_file and self.cookies_file.exists():
            opts["cookiefile"] = str(self.cookies_file)
        elif self.cookies_from_browser:
            opts["cookiesfrombrowser"] = self.cookies_from_browser
        # Runtime JS (Node/Deno) membantu challenge YouTube di versi yt-dlp baru.
        for runtime in ("node", "deno", "bun"):
            if shutil.which(runtime):
                opts["js_runtimes"] = {runtime: {}}
                break
        opts.update(extra)
        return opts

    def _try_full_sync(
        self, track: Track, job_dir: Path, progress: dict
    ) -> DownloadResult | None:
        try:
            import yt_dlp  # noqa: F401
        except ImportError:
            msg = "yt-dlp tidak terpasang (jalankan: pip install -r requirements.txt)"
            log.error(msg)
            self._note(progress, msg)
            return None

        def try_youtube() -> DownloadResult | None:
            # YouTube via yt-dlp, flat search supaya tidak memicu bot-check per hasil.
            return self._try_ytdlp_source(
                track,
                job_dir,
                progress,
                source="youtube",
                prefix="ytsearch10:",
                label="YouTube",
                queries=_build_queries(track, include_title_only=False)[:2],
            )

        def try_soundcloud() -> DownloadResult | None:
            # Multi-kueri: teaser 30 dtk disaring oleh cek durasi.
            return self._try_ytdlp_source(
                track,
                job_dir,
                progress,
                source="soundcloud",
                prefix="scsearch20:",
                label="SoundCloud",
                queries=_build_queries(track, include_title_only=True)[:3],
            )

        def try_link() -> DownloadResult | None:
            # Scraper link Spotify (Spotimate): unduh MP3 penuh dari URL track.
            return self._try_link_sync(track, job_dir, progress)

        def try_invidious() -> DownloadResult | None:
            if not self.invidious_fallback:
                return None
            return self._try_invidious_sync(track, job_dir, progress)

        has_yt_cookies = bool(
            (self.cookies_file and self.cookies_file.exists())
            or self.cookies_from_browser
        )
        if has_yt_cookies:
            # Dengan cookies YouTube biasanya paling cepat & kualitas bagus.
            order = (try_youtube, try_soundcloud, try_link, try_invidious)
        else:
            # Tanpa cookies: jangan buang waktu di bot-check YouTube.
            # SoundCloud & Spotimate tidak membutuhkan cookies sama sekali.
            order = (try_soundcloud, try_link, try_invidious, try_youtube)

        for attempt in order:
            result = attempt()
            if result:
                return result
        return None

    def _try_link_sync(
        self, track: Track, job_dir: Path, progress: dict
    ) -> DownloadResult | None:
        if not self.link_downloader:
            return None
        found = self.link_downloader.download_sync(
            track,
            job_dir,
            progress,
            note=lambda message: self._note(progress, message),
        )
        if not found:
            return None
        path, duration = found
        progress.update({"stage": "ready", "percent": 100.0})
        return DownloadResult(
            path=path,
            mode="full",
            source="Spotify link (Spotimate)",
            duration_s=float(duration or track.duration_s or 0),
            size_bytes=path.stat().st_size,
        )

    def _try_ytdlp_source(
        self,
        track: Track,
        job_dir: Path,
        progress: dict,
        *,
        source: str,
        prefix: str,
        label: str,
        queries: list[str],
    ) -> DownloadResult | None:
        progress.update({"stage": "search", "percent": 0.0, "source": f"mencari di {label}…"})
        candidates = self._search_candidates(track, prefix, label, queries, progress)
        if not candidates:
            self._note(progress, f"{label}: tidak ada kandidat full yang cocok")
            return None

        for idx, candidate in enumerate(candidates):
            progress.update(
                {
                    "stage": source,
                    "percent": 0.0,
                    "source": f"{label} · {candidate.get('title', '')[:36]}",
                }
            )
            try:
                path, info_duration = self._download_candidate(
                    candidate, job_dir, progress, source, idx
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("unduh %s gagal: %s", label, exc)
                self._note(progress, f"{label}: unduhan gagal")
                message = str(exc).lower()
                if source == "youtube" and (
                    "not a bot" in message or "sign in" in message or "login" in message
                ):
                    # Bot-check berlaku untuk IP yang sama; kandidat lain juga akan kena.
                    self._note(progress, "YouTube: kena bot-check")
                    break
                continue
            if not path:
                continue

            actual_duration = info_duration or candidate.get("duration")
            if not actual_duration:
                actual_duration = _probe_duration(path)
            if actual_duration and not duration_ok(track.duration_s, actual_duration):
                log.warning(
                    "%s: durasi hasil tidak cocok (%.0fs vs target %.0fs)",
                    label, float(actual_duration), track.duration_s,
                )
                self._note(progress, f"{label}: durasi audio tidak cocok")
                path.unlink(missing_ok=True)
                continue

            if path.suffix.lower() not in _GOOD_SUFFIXES:
                converted = _ensure_compatible(path)
                if not converted:
                    self._note(progress, f"{label}: format audio tidak didukung")
                    continue
                path = converted

            size = path.stat().st_size
            if size > self.max_bytes:
                self._note(progress, f"{label}: file melebihi {self.max_bytes // 1048576} MB")
                log.warning("file %s terlalu besar (%.1f MB)", path.name, size / 1048576)
                path.unlink(missing_ok=True)
                continue
            if size < 1024:
                path.unlink(missing_ok=True)
                continue

            if path.suffix.lower() == ".m4a":
                remuxed = _remux_faststart(path)
                if remuxed:
                    path = remuxed

            progress.update({"stage": "ready", "percent": 100.0})
            duration = float(actual_duration or track.duration_s or 0)
            return DownloadResult(
                path=path,
                mode="full",
                source=label,
                duration_s=duration,
                size_bytes=path.stat().st_size,
            )

        self._note(progress, f"{label}: semua kandidat gagal diunduh")
        return None

    def _search_candidates(
        self,
        track: Track,
        prefix: str,
        label: str,
        queries: list[str],
        progress: dict,
    ) -> list[dict]:
        import yt_dlp

        seen: set[str] = set()
        candidates: list[dict] = []
        search_opts = self._yt_dlp_opts(
            skip_download=True,
            ignoreerrors=True,
            extract_flat=True,
        )
        for query in queries:
            try:
                with yt_dlp.YoutubeDL(search_opts) as ydl:
                    info = ydl.extract_info(prefix + query, download=False)
            except Exception as exc:  # noqa: BLE001
                log.warning("%s search gagal (%s): %s", label, query, exc)
                continue
            entries = [e for e in ((info or {}).get("entries") or []) if e]
            for entry in entries:
                title = entry.get("title") or ""
                url = entry.get("webpage_url") or entry.get("url")
                if not title or not url or url in seen:
                    continue
                seen.add(url)
                duration = entry.get("duration")
                if not duration_ok(track.duration_s, duration):
                    continue
                channel = entry.get("channel") or entry.get("uploader") or ""
                score_text = f"{title} {channel}".strip()
                score = candidate_score(
                    track.title,
                    track.artists,
                    track.duration_s,
                    score_text,
                    float(duration) if duration else None,
                )
                if score < 0.12:
                    continue
                candidates.append(
                    {
                        "url": url,
                        "title": title,
                        "channel": channel,
                        "duration": float(duration) if duration else None,
                        "id": entry.get("id"),
                        "score": score,
                    }
                )
            # Kandidat sangat kuat dari kueri pertama -> tidak perlu kueri lain.
            if candidates:
                candidates.sort(key=lambda c: c["score"], reverse=True)
                top = candidates[0]
                top_dur = top.get("duration")
                close_dur = True
                if track.duration_s and top_dur:
                    close_dur = abs(float(top_dur) - track.duration_s) <= max(
                        10.0, track.duration_s * 0.05
                    )
                if top["score"] >= 0.50 and top_dur and close_dur:
                    break
        candidates.sort(key=lambda c: c["score"], reverse=True)
        # Deduplikasi berdasarkan judul juga supaya tidak mencoba mirror yang sama.
        unique: list[dict] = []
        seen_titles: set[str] = set()
        for cand in candidates:
            key = normalize_text(cand["title"])
            if key in seen_titles:
                continue
            seen_titles.add(key)
            unique.append(cand)
        if unique:
            best = unique[0]
            log.info(
                "%s kandidat %.2f: %s (target: %s — %s, %.0fs)",
                label, best["score"], best["title"], track.title,
                track.artists, best.get("duration") or 0,
            )
        return unique[:4]

    def _youtube_client_attempts(self) -> list[str | None]:
        # Coba default dulu; kalau kena bot-check coba client alternatif.
        return [None, "android_vr", "tv", "web_safari", "ios"]

    def _download_candidate(
        self,
        candidate: dict,
        job_dir: Path,
        progress: dict,
        source: str,
        idx: int,
    ) -> tuple[Path | None, float | None]:
        import yt_dlp

        def hook(data: dict) -> None:
            status = data.get("status")
            if status == "downloading":
                total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
                done = data.get("downloaded_bytes") or 0
                pct = (done / total * 100.0) if total else None
                if pct is None:
                    frag_i = data.get("fragment_index")
                    frag_n = data.get("fragment_count")
                    if frag_i and frag_n:
                        pct = frag_i / frag_n * 100.0
                if pct is not None:
                    progress["percent"] = max(0.0, min(99.0, float(pct)))
            elif status == "finished":
                progress["percent"] = 99.0

        outtmpl = str(job_dir / f"full_{source}_{idx}.%(ext)s")
        attempts = self._youtube_client_attempts() if source == "youtube" else [None]
        last_error: Exception | None = None
        for client in attempts:
            extra: dict = {
                "format": "bestaudio[ext=m4a]/bestaudio[ext=mp3]/bestaudio",
                "outtmpl": outtmpl,
                "progress_hooks": [hook],
                "noplaylist": True,
            }
            if client and source == "youtube":
                extra["extractor_args"] = {"youtube": {"player_client": [client]}}
            opts = self._yt_dlp_opts(**extra)
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(candidate["url"], download=True) or {}
                requested = info.get("requested_downloads") or []
                filepath = requested[0].get("filepath") if requested else None
                if not filepath:
                    filepath = ydl.prepare_filename(info)
                path = Path(filepath)
                if not path.exists():
                    matches = sorted(job_dir.glob(f"full_{source}_{idx}.*"))
                    path = matches[0] if matches else None
                if not path or not path.exists():
                    continue
                info_duration = info.get("duration")
                if not info_duration and requested:
                    info_duration = requested[0].get("duration")
                return path, float(info_duration) if info_duration else None
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                message = str(exc).lower()
                if source == "youtube" and (
                    "not a bot" in message or "sign in" in message or "login" in message
                ):
                    continue
                break
        if last_error:
            raise last_error
        return None, None

    # --------------------------------------------------------------- invidious
    def _get_invidious_instances(self) -> list[str]:
        now = time.time()
        if self._invidious_cache[0] > now and self._invidious_cache[1]:
            return self._invidious_cache[1]
        instances: list[str] = []
        try:
            with httpx.Client(
                timeout=8.0,
                follow_redirects=True,
                headers={"User-Agent": _DL_UA},
                proxy=self.proxy,
            ) as client:
                resp = client.get(
                    "https://api.invidious.io/instances.json",
                    params={"sort_by": "health"},
                )
            for _name, info in resp.json():
                if not isinstance(info, dict):
                    continue
                if info.get("type") == "https" and info.get("api") and info.get("uri"):
                    instances.append(str(info["uri"]).rstrip("/"))
        except Exception as exc:  # noqa: BLE001
            log.debug("daftar instance Invidious gagal: %s", exc)
        for seed in _INVIDIOUS_SEEDS:
            if seed not in instances:
                instances.append(seed)
        # Utamakan seed yang sudah terbukti dulu, lalu instance publik lain.
        instances = list(dict.fromkeys(list(_INVIDIOUS_SEEDS) + instances))
        self._invidious_cache = (now + 600.0, instances)
        return instances

    def _invidious_client(self, timeout: float = 9.0) -> httpx.Client:
        return httpx.Client(
            timeout=httpx.Timeout(timeout, connect=6.0),
            follow_redirects=True,
            headers={"User-Agent": _DL_UA},
            proxy=self.proxy,
        )

    def _try_invidious_sync(
        self, track: Track, job_dir: Path, progress: dict
    ) -> DownloadResult | None:
        progress.update(
            {"stage": "search", "percent": 0.0, "source": "mencari di YouTube (Invidious)…"}
        )
        queries = _build_queries(track, include_title_only=False)[:2]
        instances = self._get_invidious_instances()[:5]
        for base in instances:
            if not base.startswith("http"):
                continue
            try:
                with self._invidious_client(timeout=8.0) as client:
                    best = None
                    for query in queries:
                        resp = client.get(
                            f"{base}/api/v1/search",
                            params={"q": query, "type": "video"},
                        )
                        if resp.status_code != 200:
                            continue
                        for item in resp.json() or []:
                            if not isinstance(item, dict):
                                continue
                            vid = item.get("videoId")
                            title = item.get("title") or ""
                            author = item.get("author") or ""
                            length = item.get("lengthSeconds")
                            if not vid or not title:
                                continue
                            dur = float(length) if length else None
                            if not duration_ok(track.duration_s, dur):
                                continue
                            score = candidate_score(
                                track.title,
                                track.artists,
                                track.duration_s,
                                f"{title} {author}".strip(),
                                dur,
                            )
                            if best is None or score > best["score"]:
                                best = {
                                    "video_id": vid,
                                    "title": title,
                                    "author": author,
                                    "duration": dur,
                                    "score": score,
                                }
                    if not best or best["score"] < 0.12:
                        continue
                    if best["duration"] and not duration_ok(track.duration_s, best["duration"]):
                        continue
                    log.info(
                        "Invidious kandidat %.2f via %s: %s (target: %s — %s)",
                        best["score"], base, best["title"], track.title, track.artists,
                    )
                    path = self._download_invidious_stream(
                        client, base, best, job_dir, progress
                    )
                    if not path:
                        continue
                    size = path.stat().st_size
                    if size < 5000 or size > self.max_bytes:
                        path.unlink(missing_ok=True)
                        continue
                    if path.suffix.lower() == ".m4a":
                        remuxed = _remux_faststart(path)
                        if remuxed:
                            path = remuxed
                    progress.update({"stage": "ready", "percent": 100.0})
                    return DownloadResult(
                        path=path,
                        mode="full",
                        source="YouTube (Invidious)",
                        duration_s=float(best["duration"] or track.duration_s or 0),
                        size_bytes=path.stat().st_size,
                    )
            except Exception as exc:  # noqa: BLE001
                log.debug("Invidious %s gagal: %s", base, exc)
                continue
        self._note(progress, "YouTube (Invidious): gagal mendapatkan audio penuh")
        return None

    def _download_invidious_stream(
        self,
        client: httpx.Client,
        base: str,
        candidate: dict,
        job_dir: Path,
        progress: dict,
    ) -> Path | None:
        vid = candidate["video_id"]
        progress.update(
            {
                "stage": "youtube",
                "percent": 0.0,
                "source": f"Invidious · {candidate.get('title', '')[:36]}",
            }
        )
        for itag in ("140", "139"):
            dest = job_dir / f"full_invidious_{itag}.m4a"
            url = f"{base}/latest_version"
            try:
                with client.stream(
                    "GET",
                    url,
                    params={"id": vid, "itag": itag, "local": "true"},
                    timeout=httpx.Timeout(90.0, connect=10.0),
                ) as resp:
                    if resp.status_code not in (200, 206):
                        continue
                    ctype = (resp.headers.get("content-type") or "").lower()
                    if "audio" not in ctype and "video" not in ctype:
                        continue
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
                                break
                            if total:
                                progress["percent"] = max(
                                    0.0, min(99.0, got / total * 100.0)
                                )
                if dest.exists() and dest.stat().st_size > 5000:
                    return dest
                dest.unlink(missing_ok=True)
            except Exception as exc:  # noqa: BLE001
                log.debug("stream Invidious itag %s gagal: %s", itag, exc)
                dest.unlink(missing_ok=True)
        return None

    # ---------------------------------------------------------------- preview
    def _try_preview_sync(
        self,
        track: Track,
        job_dir: Path,
        progress: dict,
        spotify_preview: str | None,
    ) -> DownloadResult | None:
        def attempt(name: str, url: str, idx: int) -> DownloadResult | None:
            progress.update({"stage": "preview", "percent": 0.0, "source": name})
            dest = job_dir / f"preview_{idx}"
            path = self._download_url_sync(url, dest, progress)
            if not path:
                return None
            size = path.stat().st_size
            if size < 5000 or size > self.max_bytes:
                path.unlink(missing_ok=True)
                return None
            progress.update({"percent": 100.0, "stage": "ready"})
            return DownloadResult(
                path=path,
                mode="preview",
                source=name,
                duration_s=30.0,
                size_bytes=size,
            )

        if spotify_preview:
            result = attempt("Spotify preview", spotify_preview, 0)
            if result:
                return result

        deezer_preview = self._search_deezer(track)
        if deezer_preview:
            result = attempt("Deezer preview", deezer_preview, 1)
            if result:
                return result

        itunes_preview = self._search_itunes(track)
        if itunes_preview:
            result = attempt("iTunes preview", itunes_preview, 2)
            if result:
                return result
        return None

    def _search_deezer(self, track: Track) -> str | None:
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True, headers={"User-Agent": _DL_UA}) as client:
                resp = client.get(
                    "https://api.deezer.com/search",
                    params={"q": f"{track.title} {_primary_artist(track.artists)}", "limit": 5},
                )
            items = (resp.json() or {}).get("data") or []
        except Exception as exc:  # noqa: BLE001
            log.debug("deezer gagal: %s", exc)
            return None
        best, best_score = None, -1e9
        for item in items:
            preview = item.get("preview")
            if not preview:
                continue
            score = candidate_score(
                track.title,
                track.artists,
                track.duration_s,
                item.get("title") or "",
                None,
            )
            if score > best_score:
                best_score, best = score, preview
        return best if best_score > 0.15 else None

    def _search_itunes(self, track: Track) -> str | None:
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True, headers={"User-Agent": _DL_UA}) as client:
                resp = client.get(
                    "https://itunes.apple.com/search",
                    params={
                        "term": f"{track.title} {_primary_artist(track.artists)}",
                        "media": "music",
                        "entity": "song",
                        "limit": 5,
                    },
                )
            items = (resp.json() or {}).get("results") or []
        except Exception as exc:  # noqa: BLE001
            log.debug("itunes gagal: %s", exc)
            return None
        best, best_score = None, -1e9
        for item in items:
            preview = item.get("previewUrl")
            if not preview:
                continue
            score = candidate_score(
                track.title,
                track.artists,
                track.duration_s,
                item.get("trackName") or "",
                None,
            )
            if score > best_score:
                best_score, best = score, preview
        return best if best_score > 0.15 else None

    def _download_url_sync(self, url: str, dest_base: Path, progress: dict) -> Path | None:
        clean = url.split("?", 1)[0].lower()
        if clean.endswith(".m4a"):
            suffix = ".m4a"
        elif clean.endswith(".wav"):
            suffix = ".wav"
        else:
            suffix = ".mp3"
        dest = dest_base.with_suffix(suffix)
        try:
            with httpx.Client(
                timeout=httpx.Timeout(45.0, connect=15.0),
                follow_redirects=True,
                headers={"User-Agent": _DL_UA},
                proxy=self.proxy,
            ) as client:
                with client.stream("GET", url) as resp:
                    if resp.status_code != 200:
                        return None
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
                                    0.0, min(99.0, got / total * 100.0)
                                )
        except Exception as exc:  # noqa: BLE001
            log.debug("unduh preview gagal (%s): %s", url[:60], exc)
            dest.unlink(missing_ok=True)
            return None
        return dest if dest.exists() and dest.stat().st_size > 0 else None


def cleanup_stale_temp(temp_dir: Path, max_age_s: float = 1800.0) -> int:
    """Hapus folder unduhan sementara yang tertinggal (mis. setelah crash)."""
    import time

    root = Path(temp_dir)
    if not root.exists():
        return 0
    removed = 0
    now = time.time()
    for entry in root.iterdir():
        if not entry.is_dir() or not entry.name.startswith(("track_", "linktest_")):
            continue
        try:
            if now - entry.stat().st_mtime < max_age_s:
                continue
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1
        except OSError:
            continue
    return removed


# -------------------------------------------------------------- helper files
def _probe_duration(path: Path) -> float | None:
    ffmpeg = _ffmpeg_exe()
    if not ffmpeg:
        return None
    try:
        import subprocess

        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(path)],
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


def _ffmpeg_exe() -> str | None:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return None


def _remux_faststart(path: Path) -> Path | None:
    """Remux m4a (termasuk DASH/HLS) jadi M4A standar + faststart."""
    ffmpeg = _ffmpeg_exe()
    if not ffmpeg:
        return None
    out = path.with_name(path.stem + ".faststart.m4a")
    try:
        import subprocess

        proc = subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-i", str(path), "-c", "copy",
             "-movflags", "+faststart", str(out)],
            capture_output=True,
            timeout=90,
            check=False,
        )
        if proc.returncode == 0 and out.exists() and out.stat().st_size > 1024:
            path.unlink(missing_ok=True)
            out.rename(path)
    except Exception:  # noqa: BLE001
        out.unlink(missing_ok=True)
    return path


def _transcode_aac(path: Path, bitrate: str = "192k") -> Path | None:
    ffmpeg = _ffmpeg_exe()
    if not ffmpeg:
        return None
    out = path.with_name(path.stem + f".{bitrate}.m4a")
    try:
        import subprocess

        proc = subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-i", str(path), "-vn",
             "-c:a", "aac", "-b:a", bitrate, "-movflags", "+faststart", str(out)],
            capture_output=True,
            timeout=180,
            check=False,
        )
        if proc.returncode == 0 and out.exists() and out.stat().st_size > 1024:
            return out
    except Exception:  # noqa: BLE001
        pass
    out.unlink(missing_ok=True)
    return None


def compress_for_upload(path: Path, bitrate: str = "128k") -> Path | None:
    """Perkecil audio untuk upload ulang saat koneksi ke Telegram lambat."""
    converted = _transcode_aac(path, bitrate=bitrate)
    if converted and converted.stat().st_size >= path.stat().st_size:
        converted.unlink(missing_ok=True)
        return None
    return converted


def _ensure_compatible(path: Path) -> Path | None:
    if path.suffix.lower() in _GOOD_SUFFIXES:
        return path
    return _transcode_aac(path, bitrate="192k")


def _to_thumbnail(raw: bytes) -> bytes | None:
    try:
        from PIL import Image

        image = Image.open(io.BytesIO(raw)).convert("RGB")
        image.thumbnail((320, 320))
        for size in (320, 240, 160):
            if max(image.size) > size:
                copy = image.copy()
                copy.thumbnail((size, size))
            else:
                copy = image
            for quality in (86, 78, 68):
                buf = io.BytesIO()
                copy.save(buf, format="JPEG", quality=quality, optimize=True)
                data = buf.getvalue()
                if len(data) <= 190 * 1024:
                    return data
    except Exception:  # noqa: BLE001
        return None
    return None


def safe_filename(track: Track, suffix: str) -> str:
    base = _SAFE_NAME.sub("_", f"{track.title} - {track.artists}").strip(" ._")
    base = base[:90] or "audio"
    return base + suffix
