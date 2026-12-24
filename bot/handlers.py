from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

from aiogram import Bot, F, Router
from aiogram.enums import ChatAction, ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramNetworkError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    FSInputFile,
    Message,
)

from bot.animations import run_animated
from bot.keyboards import (
    audio_keyboard,
    download_error_keyboard,
    empty_favorites_keyboard,
    favorites_keyboard,
    history_keyboard,
    menu_keyboard,
    prompt_keyboard,
    results_keyboard,
    search_error_keyboard,
    simple_back_keyboard,
)
from bot.texts import (
    ABOUT,
    HELP,
    NON_TEXT,
    QUEUED,
    SEARCH_PROMPT,
    TOO_LONG,
    TOO_SHORT,
    UNKNOWN_COMMAND,
    audio_caption,
    download_error_text,
    download_loading_text,
    upload_error_text,
    favorites_text,
    history_text,
    results_empty_text,
    results_text,
    search_error_text,
    search_loading_text,
    welcome_text,
)
from core.config import settings
from core.db import Database
from services.banner import ensure_banner
from services.downloader import (
    AudioDownloader,
    DownloadError,
    DownloadResult,
    compress_for_upload,
    safe_filename,
)
from services.models import SearchResult, Track
from services.spotify import SpotifyClient, SpotifyError

log = logging.getLogger("handlers")

router = Router(name="spotify")

db = Database(settings.db_path)
spotify = SpotifyClient(
    proxy=settings.proxy,
    cache_ttl=settings.search_cache_ttl,
    limit=settings.search_limit,
)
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

_inflight: set[tuple[int, str]] = set()
_download_semaphore = asyncio.Semaphore(max(1, settings.max_concurrent_downloads))
_user_semaphores: dict[int, asyncio.Semaphore] = {}
_per_user_limit = max(1, settings.max_concurrent_per_user)
_banner_path = None

FAVORITES_PER_PAGE = 8


class SearchStates(StatesGroup):
    waiting = State()


# ------------------------------------------------------------------ helpers
def _init_banner():
    global _banner_path
    if _banner_path is None:
        _banner_path = ensure_banner(settings.assets_dir)
    return _banner_path


async def _safe_delete(message: Message | None) -> None:
    if not message:
        return
    with suppress(TelegramAPIError):
        await message.delete()


async def _drop_prompt(bot: Bot, state: FSMContext, chat_id: int) -> None:
    data = await state.get_data()
    pid = data.get("prompt_id")
    pchat = data.get("prompt_chat_id")
    await state.clear()
    if pid and (pchat is None or int(pchat) == int(chat_id)):
        with suppress(TelegramAPIError):
            await bot.delete_message(chat_id, int(pid))


def _user_semaphore(user_id: int) -> asyncio.Semaphore:
    sem = _user_semaphores.get(user_id)
    if sem is None:
        sem = asyncio.Semaphore(_per_user_limit)
        _user_semaphores[user_id] = sem
    return sem


def _is_media(message: Message | None) -> bool:
    if not message:
        return False
    return bool(
        message.audio
        or message.voice
        or message.document
        or message.video
        or message.video_note
        or message.animation
        or message.photo
    )


def _is_visual_media(message: Message | None) -> bool:
    return bool(message and (message.animation or message.photo))


async def _render_screen(
    bot: Bot,
    chat_id: int,
    message: Message | None,
    text: str,
    markup=None,
) -> Message:
    """Tampilkan layar menu dengan mengedit pesan yang sama (anti-spam).

    - Pesan teks  -> edit_text di tempat.
    - Banner GIF/foto -> edit_caption di tempat.
    - Pesan audio/dokumen -> dibiarkan (tidak dihapus), menu dikirim sebagai
      satu pesan baru agar file audio pengguna tidak hilang.
    """
    if message is not None:
        if _is_visual_media(message):
            try:
                return await message.edit_caption(
                    caption=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                )
            except TelegramBadRequest as exc:
                if "message is not modified" in str(exc).lower():
                    return message
            except TelegramAPIError:
                pass
            await _safe_delete(message)
        elif not _is_media(message):
            try:
                await message.edit_text(
                    text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                )
                return message
            except TelegramBadRequest as exc:
                if "message is not modified" in str(exc).lower():
                    return message
            except TelegramAPIError:
                pass
            await _safe_delete(message)
        # audio/voice/document/video: jangan diedit/dihapus
    return await bot.send_message(
        chat_id,
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )


async def _chat_action_loop(bot: Bot, chat_id: int, action: ChatAction) -> None:
    try:
        while True:
            with suppress(TelegramAPIError):
                await bot.send_chat_action(chat_id, action)
            await asyncio.sleep(4.0)
    except asyncio.CancelledError:
        pass


def _parse_dl(data: str) -> tuple[str, int | None]:
    parts = (data or "").split(":")
    track_id = parts[1] if len(parts) > 1 else ""
    acc = None
    if len(parts) > 2 and parts[2].isdigit():
        value = int(parts[2])
        acc = value if value > 0 else None
    return track_id, acc


async def _send_welcome(
    bot: Bot,
    chat_id: int,
    name: str,
    delete_message: Message | None = None,
) -> None:
    if delete_message and not _is_media(delete_message):
        await _safe_delete(delete_message)
    caption = welcome_text(name)
    banner = _init_banner()
    if banner and banner.suffix.lower() == ".gif":
        try:
            await bot.send_animation(
                chat_id,
                FSInputFile(banner),
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=menu_keyboard(),
            )
            return
        except TelegramAPIError as exc:
            log.warning("gagal kirim banner animasi: %s", exc)
    if banner and banner.suffix.lower() in (".png", ".jpg", ".jpeg"):
        try:
            await bot.send_photo(
                chat_id,
                FSInputFile(banner),
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=menu_keyboard(),
            )
            return
        except TelegramAPIError as exc:
            log.warning("gagal kirim banner: %s", exc)
    await bot.send_message(
        chat_id,
        caption,
        parse_mode=ParseMode.HTML,
        reply_markup=menu_keyboard(),
    )


async def _send_prompt(
    bot: Bot,
    chat_id: int,
    state: FSMContext,
    edit_message: Message | None = None,
) -> Message:
    await state.clear()
    msg = await _render_screen(
        bot, chat_id, edit_message, SEARCH_PROMPT, prompt_keyboard()
    )
    await state.set_state(SearchStates.waiting)
    await state.update_data(prompt_id=msg.message_id, prompt_chat_id=msg.chat.id)
    return msg


async def _run_search(
    bot: Bot,
    chat_id: int,
    user_id: int,
    query: str,
    base_message: Message | None = None,
) -> Message | None:
    if base_message is not None and not _is_media(base_message):
        status = base_message
        with suppress(TelegramAPIError):
            await status.edit_text(
                search_loading_text(query, 0), parse_mode=ParseMode.HTML
            )
    else:
        if base_message is not None:
            await _safe_delete(base_message)
        status = await bot.send_message(
            chat_id,
            search_loading_text(query, 0),
            parse_mode=ParseMode.HTML,
        )
    with suppress(TelegramAPIError):
        await bot.send_chat_action(chat_id, ChatAction.TYPING)

    try:
        result: SearchResult = await run_animated(
            spotify.search(query),
            status,
            render=lambda frame: search_loading_text(query, frame),
            interval=0.85,
        )
    except SpotifyError as exc:
        log.warning("pencarian gagal (%s): %s", query, exc)
        with suppress(TelegramAPIError):
            await status.edit_text(
                search_error_text(str(exc)),
                parse_mode=ParseMode.HTML,
                reply_markup=search_error_keyboard(),
            )
        return None
    except Exception as exc:  # noqa: BLE001
        log.exception("pencarian error tak terduga (%s)", query)
        with suppress(TelegramAPIError):
            await status.edit_text(
                search_error_text(""),
                parse_mode=ParseMode.HTML,
                reply_markup=search_error_keyboard(),
            )
        return None

    if result.hits:
        db.upsert_tracks([hit.track for hit in result.hits])
    db.add_history(user_id, query)

    if result.hits:
        text = results_text(query, result.hits)
        markup = results_keyboard(result.hits)
    else:
        text = results_empty_text(query)
        markup = simple_back_keyboard()

    with suppress(TelegramAPIError):
        await status.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
    return status


async def _handle_query(
    bot: Bot,
    chat_id: int,
    user_id: int,
    query: str,
) -> Message | None:
    clean = " ".join((query or "").split())
    if len(clean) < 2:
        return await bot.send_message(
            chat_id,
            TOO_SHORT,
            parse_mode=ParseMode.HTML,
            reply_markup=prompt_keyboard(),
        )
    if len(clean) > 150:
        return await bot.send_message(
            chat_id,
            TOO_LONG,
            parse_mode=ParseMode.HTML,
            reply_markup=prompt_keyboard(),
        )
    return await _run_search(bot, chat_id, user_id, clean)


async def _send_favorites(
    bot: Bot,
    chat_id: int,
    user_id: int,
    page: int = 0,
    edit_message: Message | None = None,
    delete_message: Message | None = None,
) -> Message | None:
    total = db.count_favorites(user_id)
    pages = max(1, (total + FAVORITES_PER_PAGE - 1) // FAVORITES_PER_PAGE)
    page = max(0, min(page, pages - 1))
    tracks = db.list_favorites(
        user_id, limit=FAVORITES_PER_PAGE, offset=page * FAVORITES_PER_PAGE
    )
    text = favorites_text(tracks, total, page, pages)
    markup = (
        favorites_keyboard(tracks, page, pages)
        if tracks
        else empty_favorites_keyboard()
    )

    if edit_message is not None:
        return await _render_screen(bot, chat_id, edit_message, text, markup)
    if delete_message is not None:
        return await _render_screen(bot, chat_id, delete_message, text, markup)
    return await bot.send_message(
        chat_id, text, parse_mode=ParseMode.HTML, reply_markup=markup
    )


async def _send_history(
    bot: Bot,
    chat_id: int,
    user_id: int,
    edit_message: Message | None = None,
    delete_message: Message | None = None,
) -> Message:
    entries = db.list_history(user_id, limit=10)
    markup = history_keyboard(entries) if entries else simple_back_keyboard()
    target = edit_message or delete_message
    if target is not None:
        return await _render_screen(bot, chat_id, target, history_text(entries), markup)
    return await bot.send_message(
        chat_id,
        history_text(entries),
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )


async def _deliver_track(
    bot: Bot,
    chat_id: int,
    user_id: int,
    track_id: str,
    acc: int | None,
    preview_only: bool = False,
) -> None:
    track = db.get_track(track_id)
    if track is None:
        fallback_track, _preview = await spotify.fetch_embed(track_id)
        if fallback_track and fallback_track.title:
            track = fallback_track
            db.upsert_track(track)
    if track is None:
        await bot.send_message(
            chat_id,
            "😕 <b>Lagu tidak ditemukan.</b>\nSilakan cari ulang lagunya.",
            parse_mode=ParseMode.HTML,
            reply_markup=simple_back_keyboard(),
        )
        return

    progress: dict = {"stage": "search", "percent": 0.0, "source": ""}
    status = await bot.send_message(
        chat_id,
        download_loading_text(track, progress, 0),
        parse_mode=ParseMode.HTML,
    )
    keepalive = asyncio.create_task(
        _chat_action_loop(bot, chat_id, ChatAction.UPLOAD_DOCUMENT)
    )
    result: DownloadResult | None = None
    try:
        try:
            async with _user_semaphore(user_id):
                async with _download_semaphore:
                    job = (
                        downloader.download_preview(track, progress)
                        if preview_only
                        else downloader.download(track, progress)
                    )
                    result = await run_animated(
                        job,
                        status,
                        render=lambda frame: download_loading_text(
                            track, progress, frame
                        ),
                        interval=1.0,
                    )
        except DownloadError as exc:
            log.warning("download gagal %s: %s", track.id, exc)
            with suppress(TelegramAPIError):
                await status.edit_text(
                    download_error_text(track, str(exc)),
                    parse_mode=ParseMode.HTML,
                    reply_markup=download_error_keyboard(track.id, acc),
                )
            return
        except Exception as exc:  # noqa: BLE001
            log.exception("download error tak terduga %s", track.id)
            with suppress(TelegramAPIError):
                await status.edit_text(
                    download_error_text(track, str(exc)),
                    parse_mode=ParseMode.HTML,
                    reply_markup=download_error_keyboard(track.id, acc),
                )
            return

        thumbnail = await downloader.make_thumbnail(track)
        caption = audio_caption(track, acc, result.mode, result.source)
        is_fav = db.is_favorite(user_id, track.id)
        send_timeout = max(120, int(settings.upload_timeout))

        async def send_audio_file(path: Path, timeout_s: int) -> None:
            thumb_input = (
                BufferedInputFile(thumbnail, filename="cover.jpg")
                if thumbnail
                else None
            )
            await bot.send_audio(
                chat_id,
                FSInputFile(path, filename=safe_filename(track, path.suffix)),
                title=track.title[:100],
                performer=track.artists[:100],
                duration=int(round(result.duration_s or track.duration_s)),
                thumbnail=thumb_input,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=audio_keyboard(track.id, is_fav, acc),
                request_timeout=timeout_s,
            )

        extra_path: Path | None = None
        send_path = result.path
        if result.path.stat().st_size > 5 * 1024 * 1024:
            # File > 5 MB: kecilkan dulu agar upload ke Telegram tidak timeout.
            with suppress(TelegramAPIError):
                await status.edit_text(
                    "🗜️ <b>Mengompres audio…</b>\n\n"
                    f"<b>{track.title[:48]}</b>\n"
                    "<i>Ukuran file diperkecil agar upload lebih cepat.</i>",
                    parse_mode=ParseMode.HTML,
                )
            smaller = await asyncio.to_thread(
                compress_for_upload, result.path, "128k"
            )
            if smaller:
                extra_path = smaller
                send_path = smaller
        try:
            try:
                await send_audio_file(send_path, send_timeout)
            except TelegramNetworkError as exc:
                log.warning(
                    "send_audio timeout %s: %s — coba ulang dengan file lebih kecil",
                    track.id,
                    exc,
                )
                with suppress(TelegramAPIError):
                    await status.edit_text(
                        "📤 <b>Upload lambat…</b>\n\n"
                        f"<b>{track.title[:48]}</b>\n"
                        "<i>Mencoba ulang dengan ukuran file lebih kecil…</i>",
                        parse_mode=ParseMode.HTML,
                    )
                if not extra_path:
                    extra_path = await asyncio.to_thread(
                        compress_for_upload, result.path, "128k"
                    )
                await send_audio_file(extra_path or result.path, send_timeout)
        except TelegramAPIError as exc:
            log.warning("send_audio gagal %s: %s", track.id, exc)
            detail = str(exc) or type(exc).__name__
            with suppress(TelegramAPIError):
                await status.edit_text(
                    upload_error_text(track, detail),
                    parse_mode=ParseMode.HTML,
                    reply_markup=download_error_keyboard(track.id, acc),
                )
            return
        finally:
            if extra_path:
                extra_path.unlink(missing_ok=True)
        await _safe_delete(status)
    finally:
        keepalive.cancel()
        with suppress(asyncio.CancelledError):
            await keepalive
        if result is not None:
            downloader.cleanup(result.path)


# ----------------------------------------------------------------- commands
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await _drop_prompt(message.bot, state, message.chat.id)
    await _send_welcome(
        message.bot,
        message.chat.id,
        message.from_user.first_name or "Sobat",
    )


@router.message(Command("help", "bantuan"))
async def cmd_help(message: Message, state: FSMContext) -> None:
    await _drop_prompt(message.bot, state, message.chat.id)
    await message.answer(
        HELP, parse_mode=ParseMode.HTML, reply_markup=simple_back_keyboard()
    )


@router.message(Command("about", "tentang"))
async def cmd_about(message: Message, state: FSMContext) -> None:
    await _drop_prompt(message.bot, state, message.chat.id)
    await message.answer(
        ABOUT, parse_mode=ParseMode.HTML, reply_markup=simple_back_keyboard()
    )


@router.message(Command("search", "cari"))
async def cmd_search(
    message: Message, command: CommandObject, state: FSMContext
) -> None:
    await _drop_prompt(message.bot, state, message.chat.id)
    query = (command.args or "").strip()
    if query:
        await _handle_query(
            message.bot, message.chat.id, message.from_user.id, query
        )
        return
    await _send_prompt(message.bot, message.chat.id, state)


@router.message(Command("favorit", "favorites"))
async def cmd_favorites(message: Message, state: FSMContext) -> None:
    await _drop_prompt(message.bot, state, message.chat.id)
    await _send_favorites(message.bot, message.chat.id, message.from_user.id)


@router.message(Command("riwayat", "history"))
async def cmd_history(message: Message, state: FSMContext) -> None:
    await _drop_prompt(message.bot, state, message.chat.id)
    await _send_history(message.bot, message.chat.id, message.from_user.id)


@router.message(Command("cancel", "batal"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await _drop_prompt(message.bot, state, message.chat.id)
    await message.answer(
        "✅ Dibatalkan. Ketik nama lagu kapan saja atau pilih menu.",
        parse_mode=ParseMode.HTML,
        reply_markup=menu_keyboard(),
    )


# -------------------------------------------------------------- text input
@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message, state: FSMContext) -> None:
    await _drop_prompt(message.bot, state, message.chat.id)
    await _handle_query(
        message.bot, message.chat.id, message.from_user.id, message.text or ""
    )


@router.message(F.text.startswith("/"))
async def unknown_command(message: Message) -> None:
    await message.answer(
        UNKNOWN_COMMAND,
        parse_mode=ParseMode.HTML,
        reply_markup=simple_back_keyboard(),
    )


@router.message()
async def non_text(message: Message) -> None:
    await message.answer(
        NON_TEXT, parse_mode=ParseMode.HTML, reply_markup=prompt_keyboard()
    )


# --------------------------------------------------------------- callbacks
@router.callback_query(F.data.startswith("menu:"))
async def on_menu(callback: CallbackQuery, state: FSMContext) -> None:
    action = (callback.data or "").split(":", 1)[1]
    bot = callback.bot
    chat_id = callback.message.chat.id
    user_id = callback.from_user.id
    await callback.answer()

    if action == "home":
        await _drop_prompt(bot, state, chat_id)
        await _render_screen(
            bot,
            chat_id,
            callback.message,
            welcome_text(callback.from_user.first_name or "Sobat"),
            menu_keyboard(),
        )
        return

    if action == "search":
        await _drop_prompt(bot, state, chat_id)
        await _send_prompt(bot, chat_id, state, edit_message=callback.message)
        return

    if action == "fav":
        await _drop_prompt(bot, state, chat_id)
        await _send_favorites(
            bot,
            chat_id,
            user_id,
            page=0,
            edit_message=callback.message,
        )
        return

    if action == "hist":
        await _drop_prompt(bot, state, chat_id)
        await _send_history(
            bot, chat_id, user_id, edit_message=callback.message
        )
        return

    if action == "help":
        await _drop_prompt(bot, state, chat_id)
        await _render_screen(
            bot, chat_id, callback.message, HELP, simple_back_keyboard()
        )
        return

    if action == "about":
        await _drop_prompt(bot, state, chat_id)
        await _render_screen(
            bot, chat_id, callback.message, ABOUT, simple_back_keyboard()
        )
        return


@router.callback_query(F.data.startswith("favp:"))
async def on_favorites_page(callback: CallbackQuery) -> None:
    try:
        page = int((callback.data or "").split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Halaman tidak valid.")
        return
    await callback.answer()
    await _send_favorites(
        callback.bot,
        callback.message.chat.id,
        callback.from_user.id,
        page=page,
        edit_message=callback.message,
    )


@router.callback_query(F.data.startswith("hs:"))
async def on_history_pick(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        index = int((callback.data or "").split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Riwayat tidak valid.")
        return
    entries = db.list_history(callback.from_user.id, limit=10)
    if index < 0 or index >= len(entries):
        await callback.answer("Riwayat sudah berubah, buka ulang dari menu.", show_alert=True)
        return
    query = entries[index][0]
    await callback.answer(f"🔍 Mencari “{query[:40]}”…")
    await _drop_prompt(callback.bot, state, callback.message.chat.id)
    await _run_search(
        callback.bot,
        callback.message.chat.id,
        callback.from_user.id,
        query,
        base_message=callback.message,
    )


@router.callback_query(F.data.startswith("fav:"))
async def on_favorite_toggle(callback: CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) < 2 or not parts[1]:
        await callback.answer("Data tidak valid.")
        return
    track_id = parts[1]
    acc = None
    if len(parts) > 2 and parts[2].isdigit():
        value = int(parts[2])
        acc = value if value > 0 else None
    is_fav = db.toggle_favorite(callback.from_user.id, track_id)
    with suppress(TelegramAPIError):
        await callback.message.edit_reply_markup(
            reply_markup=audio_keyboard(track_id, is_fav, acc)
        )
    await callback.answer(
        "❤️ Ditambahkan ke favorit" if is_fav else "💔 Dihapus dari favorit"
    )


@router.callback_query(F.data.startswith("dl:"))
async def on_download(callback: CallbackQuery) -> None:
    track_id, acc = _parse_dl(callback.data or "")
    chat_id = callback.message.chat.id
    if not track_id:
        await callback.answer("Data lagu tidak valid.", show_alert=True)
        return
    key = (chat_id, track_id)
    if key in _inflight:
        await callback.answer(QUEUED, show_alert=False)
        return
    await callback.answer("⏳ Menyiapkan audio…")
    _inflight.add(key)
    try:
        await _deliver_track(
            callback.bot,
            chat_id,
            callback.from_user.id,
            track_id,
            acc,
        )
    finally:
        _inflight.discard(key)


@router.callback_query(F.data.startswith("pv:"))
async def on_preview(callback: CallbackQuery) -> None:
    track_id, acc = _parse_dl(callback.data or "")
    chat_id = callback.message.chat.id
    if not track_id:
        await callback.answer("Data lagu tidak valid.", show_alert=True)
        return
    key = (chat_id, track_id)
    if key in _inflight:
        await callback.answer(QUEUED, show_alert=False)
        return
    await callback.answer("🎧 Menyiapkan preview 30 detik…")
    _inflight.add(key)
    try:
        await _deliver_track(
            callback.bot,
            chat_id,
            callback.from_user.id,
            track_id,
            acc,
            preview_only=True,
        )
    finally:
        _inflight.discard(key)


@router.callback_query()
async def on_unknown_callback(callback: CallbackQuery) -> None:
    await callback.answer("Tombol sudah kedaluwarsa. Silakan cari ulang.", show_alert=False)


async def shutdown() -> None:
    await spotify.close()
    await downloader.close()
    db.close()
