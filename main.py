from __future__ import annotations

import asyncio
import logging
import sys
from logging.handlers import RotatingFileHandler

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, ErrorEvent

from bot import handlers
from core.config import settings
from services.banner import ensure_banner
from services.downloader import cleanup_stale_temp

_COMMANDS = [
    ("start", "Mulai & buka menu utama"),
    ("search", "Cari lagu di Spotify"),
    ("favorit", "Daftar lagu favorit"),
    ("riwayat", "Riwayat pencarian"),
    ("bantuan", "Cara memakai bot"),
    ("tentang", "Tentang bot"),
]


def _setup_logging() -> None:
    handlers_list: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    try:
        handlers_list.append(
            RotatingFileHandler(
                settings.log_path,
                maxBytes=5 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
        )
    except OSError:
        pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        handlers=handlers_list,
        force=True,
    )
    # httpx cukup warning agar log tidak penuh request biasa.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


log = logging.getLogger("main")


async def main() -> None:
    _setup_logging()
    if not settings.token_ready:
        raise SystemExit(
            "Bot token belum diisi.\n"
            "1) Buka file config.json di folder proyek\n"
            "2) Isi \"bot_token\" dengan token dari @BotFather\n"
            "3) Jalankan ulang: python main.py"
        )

    settings.temp_dir.mkdir(parents=True, exist_ok=True)
    removed = cleanup_stale_temp(settings.temp_dir)
    if removed:
        log.info("membersihkan %d folder sementara lama", removed)
    ensure_banner(settings.assets_dir)

    session_kwargs = {"timeout": float(max(60, settings.upload_timeout))}
    if settings.proxy:
        try:
            session_kwargs["proxy"] = settings.proxy
            session = AiohttpSession(**session_kwargs)
        except Exception as exc:  # noqa: BLE001
            log.warning("proxy Telegram tidak bisa dipakai (%s); lanjut tanpa proxy", exc)
            session = AiohttpSession(timeout=float(max(60, settings.upload_timeout)))
    else:
        session = AiohttpSession(**session_kwargs)
    bot = Bot(
        settings.bot_token,
        session=session,
        default=DefaultBotProperties(
            parse_mode=ParseMode.HTML,
            link_preview_is_disabled=True,
        ),
    )
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(handlers.router)

    @dp.errors.register
    async def on_error(event: ErrorEvent) -> bool:
        exc = event.exception
        if isinstance(exc, TelegramBadRequest) and (
            "query is too old" in str(exc) or "query ID is invalid" in str(exc)
        ):
            # Tombol lama yang baru diproses setelah bot restart: abaikan diam-diam.
            log.info("callback kedaluwarsa diabaikan")
            return True
        log.exception("Unhandled update error: %s", exc)
        return True

    try:
        await bot.set_my_commands(
            [BotCommand(command=name, description=desc) for name, desc in _COMMANDS]
        )
    except TelegramAPIError as exc:
        log.warning("gagal set_my_commands: %s", exc)

    log.info("Spotify Music Bot mulai polling…")
    try:
        await dp.start_polling(
            bot,
            allowed_updates=dp.resolve_used_update_types(),
        )
    finally:
        log.info("Menghentikan bot…")
        await handlers.shutdown()
        await bot.session.close()
        log.info("Bot berhenti dengan bersih.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit) as exc:
        if isinstance(exc, SystemExit) and exc.code:
            pass
        else:
            print("\nBot dihentikan.")
