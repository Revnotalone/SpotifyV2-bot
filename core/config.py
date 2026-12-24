from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config.json"
EXAMPLE_PATH = BASE_DIR / "config.example.json"


def _read_config() -> dict:
    if not CONFIG_PATH.exists() and EXAMPLE_PATH.exists():
        try:
            CONFIG_PATH.write_text(EXAMPLE_PATH.read_text(encoding="utf-8"), encoding="utf-8")
        except OSError:
            pass
    path = CONFIG_PATH if CONFIG_PATH.exists() else EXAMPLE_PATH
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


_raw = _read_config()


def _get(key: str, default=None):
    value = _raw.get(key, default)
    return default if value is None else value


def _resolve_path(value: str, default: str) -> Path:
    raw = Path(value or default).expanduser()
    return raw if raw.is_absolute() else (BASE_DIR / raw)


def _as_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes", "ya", "on"):
            return True
        if lowered in ("0", "false", "no", "tidak", "off"):
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


@dataclass(frozen=True)
class Settings:
    # Semua konfigurasi hanya dibaca dari config.json (tanpa environment variable).
    bot_token: str = str(_get("bot_token", "")).strip()
    proxy: str = str(_get("proxy", "")).strip()
    max_audio_mb: float = _as_float(_get("max_audio_mb", 48), 48.0)
    search_cache_ttl: int = _as_int(_get("search_cache_ttl", 600), 600)
    search_limit: int = _as_int(_get("search_limit", 10), 10)
    download_timeout: int = _as_int(_get("download_timeout", 180), 180)
    upload_timeout: int = _as_int(_get("upload_timeout", 300), 300)
    max_concurrent_downloads: int = _as_int(_get("max_concurrent_downloads", 6), 6)
    max_concurrent_per_user: int = _as_int(_get("max_concurrent_per_user", 2), 2)
    allow_preview: bool = _as_bool(_get("allow_preview", False), False)
    invidious_fallback: bool = _as_bool(_get("invidious_fallback", True), True)
    youtube_cookies_file: str = str(
        _get("youtube_cookies_file", _get("cookies_file", ""))
    ).strip()
    youtube_cookies_from_browser: str = str(_get("youtube_cookies_from_browser", "")).strip()
    temp_dir: Path = _resolve_path(str(_get("temp_dir", "data/tmp")), "data/tmp")
    db_path: Path = _resolve_path(str(_get("db_path", "data/spotify_bot.db")), "data/spotify_bot.db")
    assets_dir: Path = BASE_DIR / "assets"
    log_path: Path = BASE_DIR / "bot.log"

    @property
    def cookies_file(self) -> Path | None:
        """Alias kompatibilitas untuk kode lama."""
        return self.cookies_file_path

    @property
    def cookies_file_path(self) -> Path | None:
        value = self.youtube_cookies_file
        if not value:
            return None
        raw = Path(value).expanduser()
        return raw if raw.is_absolute() else (BASE_DIR / raw)

    @property
    def token_ready(self) -> bool:
        return bool(self.bot_token) and not self.bot_token.startswith(("PASTE_", "<", "YOUR_"))


settings = Settings()
