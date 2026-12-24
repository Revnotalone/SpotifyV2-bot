from __future__ import annotations

"""Smoke test live: cek scraping Spotify + (opsional) unduh audio.

Jalankan dari akar proyek:
    python tests/smoke_live.py "hindia secukupnya"
    python tests/smoke_live.py "hindia secukupnya" --download
"""

import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import settings  # noqa: E402
from services.downloader import AudioDownloader  # noqa: E402
from services.spotify import SpotifyClient  # noqa: E402


async def main() -> None:
    import logging

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    query = sys.argv[1] if len(sys.argv) > 1 else "hindia secukupnya"
    do_download = "--download" in sys.argv
    spotify = SpotifyClient(
        proxy=settings.proxy,
        cache_ttl=settings.search_cache_ttl,
        limit=settings.search_limit,
    )
    try:
        started = time.time()
        result = await spotify.search(query)
        print(f"Query: {query!r} — {len(result.hits)} hasil ({time.time() - started:.1f}s)")
        for i, hit in enumerate(result.hits, 1):
            t = hit.track
            print(
                f"{i:2d}. [{hit.accuracy:3d}%] {t.title} — {t.artists} "
                f"({t.duration_label}) • {t.album}"
            )
        if do_download and result.hits:
            track = result.hits[0].track
            downloader = AudioDownloader(
                temp_dir=settings.temp_dir,
                proxy=settings.proxy,
                max_audio_mb=settings.max_audio_mb,
                timeout=settings.download_timeout,
                spotify=spotify,
                cookies_file=settings.cookies_file_path,
                cookies_from_browser=settings.youtube_cookies_from_browser,
                invidious_fallback=settings.invidious_fallback,
                allow_preview=settings.allow_preview,
            )
            progress = {"stage": "search", "percent": 0.0, "source": ""}
            started = time.time()
            try:
                res = await downloader.download(track, progress)
                print(
                    f"Download OK: mode={res.mode} source={res.source} "
                    f"size={res.size_bytes / 1048576:.2f} MB in {time.time() - started:.1f}s"
                )
                downloader.cleanup(res.path)
            finally:
                await downloader.close()
    finally:
        await spotify.close()


if __name__ == "__main__":
    asyncio.run(main())
