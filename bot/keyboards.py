from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.texts import clip
from services.models import Track


def _btn(text: str, callback_data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=callback_data)


def _url_btn(text: str, url: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, url=url)


def _dl_cb(track_id: str, acc: int | None = None) -> str:
    return f"dl:{track_id}:{acc}" if acc is not None else f"dl:{track_id}"


def menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn("🔍 Cari Lagu", "menu:search")],
            [_btn("❤️ Favorit", "menu:fav"), _btn("🕘 Riwayat", "menu:hist")],
            [_btn("❓ Bantuan", "menu:help"), _btn("ℹ️ Tentang", "menu:about")],
        ]
    )


def prompt_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[_btn("🏠 Menu Utama", "menu:home")]]
    )


def results_keyboard(hits) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for i, hit in enumerate(hits, 1):
        t = hit.track
        label = f"{i} · {clip(t.title, 24)} — {clip(t.artists, 15)} · {hit.accuracy}%"
        rows.append([_btn(label, _dl_cb(t.id, hit.accuracy))])
    rows.append([_btn("🔍 Cari Lain", "menu:search"), _btn("🏠 Menu", "menu:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def audio_keyboard(track_id: str, is_fav: bool, acc: int | None = None) -> InlineKeyboardMarkup:
    fav_label = "💔 Hapus Favorit" if is_fav else "❤️ Favorit"
    fav_cb = f"fav:{track_id}:{acc if acc is not None else 0}"
    url = f"https://open.spotify.com/track/{track_id}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn("🔁 Kirim Ulang", _dl_cb(track_id, acc)), _btn(fav_label, fav_cb)],
            [_url_btn("🔗 Spotify", url), _btn("🔍 Cari Lain", "menu:search")],
            [_btn("🏠 Menu Utama", "menu:home")],
        ]
    )


def _pv_cb(track_id: str, acc: int | None = None) -> str:
    return f"pv:{track_id}:{acc}" if acc is not None else f"pv:{track_id}"


def download_error_keyboard(track_id: str, acc: int | None = None) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn("🔁 Coba Lagi", _dl_cb(track_id, acc)), _btn("🎧 Preview 30 dtk", _pv_cb(track_id, acc))],
            [_btn("🔍 Cari Lain", "menu:search"), _btn("🏠 Menu Utama", "menu:home")],
        ]
    )


def search_error_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn("🔁 Coba Lagi", "menu:search"), _btn("🏠 Menu", "menu:home")]
        ]
    )


def favorites_keyboard(
    tracks: list[Track], page: int, pages: int
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for t in tracks:
        label = f"▶️ {clip(t.title, 25)} — {clip(t.artists, 15)}"
        rows.append([_btn(label, _dl_cb(t.id))])

    if pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(_btn("◀️ Sebelumnya", f"favp:{page - 1}"))
        nav.append(_btn(f"📄 {page + 1}/{pages}", f"favp:{page}"))
        if page < pages - 1:
            nav.append(_btn("Berikutnya ▶️", f"favp:{page + 1}"))
        rows.append(nav)

    rows.append([_btn("🔍 Cari Lagu", "menu:search"), _btn("🏠 Menu", "menu:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def history_keyboard(entries) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for i, (query, _ts) in enumerate(entries):
        rows.append([_btn(f"🔍 {clip(query, 40)}", f"hs:{i}")])
    rows.append([_btn("🔍 Cari Lagu", "menu:search"), _btn("🏠 Menu", "menu:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def simple_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn("🔍 Cari Lagu", "menu:search"), _btn("🏠 Menu", "menu:home")]
        ]
    )


def empty_favorites_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn("🔍 Cari Lagu", "menu:search"), _btn("🏠 Menu", "menu:home")]
        ]
    )
