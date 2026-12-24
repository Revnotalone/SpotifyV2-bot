from __future__ import annotations

import html
import time
from pathlib import Path
from typing import Iterable

from services.models import Track


def esc(value: str) -> str:
    return html.escape(str(value), quote=True)


def clip(value: str, limit: int) -> str:
    value = " ".join(str(value).split())
    if len(value) <= limit:
        return value
    return value[: max(1, limit - 1)].rstrip() + "…"


WELCOME = (
    "🎧 <b>Spotify Music Bot</b>\n"
    "<i>Cari lagu, pilih, langsung dengar.</i>\n\n"
    "Halo, <b>{name}</b>! 👋\n"
    "Ketik <b>judul lagu</b> atau <b>artis</b> langsung di chat, contoh:\n"
    "• <code>hindia secukupnya</code>\n"
    "• <code>never gonna give you up</code>\n\n"
    "Bot menampilkan <b>10 lagu teratas Spotify</b> lengkap dengan skor "
    "kecocokan. Klik salah satu tombol untuk menerima audionya. 🎵"
)

SEARCH_PROMPT = (
    "🔍 <b>Cari Lagu</b>\n\n"
    "Ketik nama lagu atau artis di chat sekarang.\n"
    "<i>Contoh: <code>tulus hujan bulan juni</code></i>"
)


def welcome_text(name: str) -> str:
    return WELCOME.format(name=esc(name or "Sobat"))


def search_loading_text(query: str, frame: int) -> str:
    frames = [
        "▰▱▱▱▱▱▱▱",
        "▰▰▱▱▱▱▱▱",
        "▰▰▰▱▱▱▱▱",
        "▰▰▰▰▱▱▱▱",
        "▱▰▰▰▰▱▱▱",
        "▱▱▰▰▰▰▱▱",
        "▱▱▱▰▰▰▰▱",
        "▱▱▱▱▰▰▰▰",
    ]
    bar = frames[frame % len(frames)]
    return (
        "🔎 <b>Mencari di Spotify…</b>\n\n"
        f"<code>{bar}</code>  <i>mencocokkan “{esc(clip(query, 60))}”</i>\n"
        "🎵 <i>Mengambil 10 lagu teratas</i>"
    )


def results_text(query: str, hits) -> str:
    if not hits:
        return results_empty_text(query)
    lines = [
        "🎧 <b>Hasil Pencarian</b>",
        f"🔍 <i>“{esc(clip(query, 70))}”</i>",
        f"<b>{len(hits)} lagu teratas</b> • klik tombol untuk memutar audio",
        "",
    ]
    for i, hit in enumerate(hits, 1):
        t = hit.track
        lines.append(
            f"<b>{i}.</b> <b>{esc(clip(t.title, 48))}</b> — {esc(clip(t.artists, 36))}\n"
            f"     💿 {esc(clip(t.album or 'Single', 34))} • ⏱ {t.duration_label} • 🎯 <b>{hit.accuracy}%</b>"
        )
    return "\n".join(lines)


def results_empty_text(query: str) -> str:
    return (
        "🫥 <b>Tidak ada hasil</b>\n\n"
        f"Spotify tidak menemukan lagu untuk “{esc(clip(query, 70))}”.\n"
        "Coba ejaan lain atau tambahkan nama artis."
    )


def search_error_text(detail: str = "") -> str:
    extra = f"\n<code>{esc(clip(detail, 120))}</code>" if detail else ""
    return (
        "⚠️ <b>Pencarian gagal</b>\n\n"
        "Spotify tidak bisa dihubungi saat ini. Coba lagi sebentar lagi."
        f"{extra}"
    )


def download_loading_text(track: Track, progress: dict, frame: int) -> str:
    pct = float(progress.get("percent") or 0.0)
    stage = str(progress.get("stage") or "search")
    source = str(progress.get("source") or "")

    stage_label = {
        "search": "🔍 Mencari audio terbaik…",
        "youtube": "⬇️ Mengunduh dari YouTube…",
        "soundcloud": "⬇️ Mengunduh dari SoundCloud…",
        "link": "🔗 Mengambil audio dari link Spotify…",
        "preview": "🎧 Menyiapkan preview resmi 30 detik…",
        "ready": "✅ Audio siap! Mengirim ke chat…",
    }.get(stage, "⚙️ Memproses audio…")

    width = 10
    if stage in ("search", "preview") or pct <= 0:
        pos = frame % (width + 3)
        cells = []
        for i in range(width):
            cells.append("▰" if pos - 2 <= i <= pos else "▱")
        bar = "".join(cells)
        pct_label = "···"
    else:
        filled = max(0, min(width, round(width * pct / 100)))
        bar = "▰" * filled + "▱" * (width - filled)
        pct_label = f"{pct:3.0f}%"

    src_line = f"\n<i>sumber: {esc(source)}</i>" if source and stage != "search" else ""
    return (
        "🎵 <b>Menyiapkan Audio</b>\n\n"
        f"<b>{esc(clip(track.title, 48))}</b>\n"
        f"👤 {esc(clip(track.artists, 42))}\n\n"
        f"<code>{bar}</code> <b>{pct_label}</b>\n"
        f"{stage_label}{src_line}"
    )


def download_error_text(track: Track, detail: str = "") -> str:
    extra = f"\n<code>{esc(clip(detail, 240))}</code>" if detail else ""
    return (
        "😔 <b>Audio penuh gagal diambil</b>\n\n"
        f"<b>{esc(clip(track.title, 48))}</b> — {esc(clip(track.artists, 36))}\n"
        "Tidak ada sumber audio penuh yang cocok. Kamu bisa coba lagi, "
        "atau kirim preview 30 detik lewat tombol di bawah."
        f"{extra}"
    )


def upload_error_text(track: Track, detail: str = "") -> str:
    extra = f"\n<code>{esc(clip(detail, 200))}</code>" if detail else ""
    return (
        "📤 <b>Gagal mengirim audio ke Telegram</b>\n\n"
        f"<b>{esc(clip(track.title, 48))}</b> — {esc(clip(track.artists, 36))}\n"
        "Audio sudah berhasil diunduh, tetapi upload ke Telegram timeout "
        "(koneksi lambat). Bot sudah mencoba ulang dengan file lebih kecil. "
        "Tekan <b>🔁 Kirim Ulang</b> untuk mencoba lagi."
        f"{extra}"
    )


def audio_caption(track: Track, accuracy_value: int | None, mode: str, source: str) -> str:
    lines = [
        f"🎵 <b>{esc(clip(track.title, 70))}</b>",
        f"👤 {esc(clip(track.artists, 60))}",
    ]
    if track.album:
        lines.append(f"💿 {esc(clip(track.album, 60))}")
    meta = f"⏱ {'0:30 (preview)' if mode == 'preview' else track.duration_label}"
    if accuracy_value is not None:
        meta += f" • 🎯 {accuracy_value}% cocok"
    lines.append(meta)
    if mode == "preview":
        lines.append("🎧 <i>Preview resmi 30 detik — audio penuh tidak tersedia dari sumber.</i>")
    elif source:
        lines.append(f"<i>sumber audio: {esc(source)}</i>")
    lines.append(f'🔗 <a href="{esc(track.spotify_url)}">Buka di Spotify</a>')
    return "\n".join(lines)


def favorites_text(tracks: Iterable[Track], total: int, page: int, pages: int) -> str:
    tracks = list(tracks)
    if not tracks and page == 0:
        return (
            "❤️ <b>Favorit Saya</b>\n\n"
            "Belum ada lagu favorit.\n"
            "Cari lagu, lalu tekan tombol <b>❤️ Favorit</b> di pesan audio."
        )
    lines = [
        "❤️ <b>Favorit Saya</b>",
        f"<i>{total} lagu tersimpan</i>",
        "",
    ]
    for i, t in enumerate(tracks, 1):
        lines.append(
            f"<b>{page * 8 + i}.</b> {esc(clip(t.title, 42))} — {esc(clip(t.artists, 30))}\n"
            f"     ⏱ {t.duration_label}"
        )
    if pages > 1:
        lines.append(f"\n<i>Halaman {page + 1}/{pages}</i>")
    return "\n".join(lines)


def history_text(entries) -> str:
    if not entries:
        return (
            "🕘 <b>Riwayat Pencarian</b>\n\n"
            "Belum ada riwayat. Ketik nama lagu untuk mulai mencari."
        )
    lines = ["🕘 <b>Riwayat Pencarian</b>", "<i>Klik untuk mencari ulang:</i>", ""]
    for i, (query, _ts) in enumerate(entries, 1):
        lines.append(f"<b>{i}.</b> {esc(clip(query, 48))}")
    return "\n".join(lines)


HELP = (
    "❓ <b>Bantuan</b>\n\n"
    "<b>Cara pakai</b>\n"
    "1. Ketik nama lagu / artis langsung di chat (atau tekan <b>🔍 Cari Lagu</b>).\n"
    "2. Bot menampilkan <b>10 lagu teratas</b> dari Spotify beserta skor kecocokan.\n"
    "3. Klik salah satu tombol lagu → bot mengunduh dan mengirim audionya.\n"
    "4. Di pesan audio kamu bisa membuka Spotify, menyimpan ke favorit, atau mengirim ulang.\n\n"
    "<b>Skor kecocokan</b>\n"
    "50% cakupan kata kunci di judul+artis, 30% kemiripan judul, 20% cakupan judul. "
    "Judul yang persis sama mendapat 100%.\n\n"
    "<b>Sumber audio</b>\n"
    "Audio penuh dicari otomatis dari YouTube, SoundCloud, lalu scraper link Spotify "
    "(dicocokkan dengan judul, artis, dan durasi Spotify). Preview 30 detik hanya dikirim "
    "bila kamu menekan tombol preview atau mengaktifkan allow_preview di config.json.\n\n"
    "<b>Tombol</b>\n"
    "• 🔍 Cari Lagu — mulai pencarian baru\n"
    "• ❤️ Favorit — simpan / lihat lagu favorit\n"
    "• 🕘 Riwayat — pencarian terakhir\n"
    "• 🔁 Kirim Ulang — kirim audio yang sama sekali lagi\n\n"
    "<b>Perintah</b>\n"
    "/start • /search • /favorit • /riwayat • /bantuan • /tentang"
)

ABOUT = (
    "ℹ️ <b>Tentang Bot</b>\n\n"
    "🎧 <b>Spotify Music Bot</b> — Telegram bot pencarian & pemutar audio.\n\n"
    "• Data 10 lagu teratas diambil langsung dari web player "
    "<a href=\"https://open.spotify.com/\">open.spotify.com</a>.\n"
    "• Audio dikirim sebagai file audio Telegram (maks. 48 MB) dengan cover dan metadata.\n"
    "• Favorit & riwayat tersimpan lokal di SQLite.\n"
    "• Antarmuka full inline button, animasi loading, dan progress unduhan."
)

UNKNOWN_COMMAND = (
    "🤔 Perintah tidak dikenal.\n\n"
    "Ketik nama lagu langsung, atau pilih menu di bawah."
)

NON_TEXT = (
    "🎵 Kirim <b>nama lagu</b> dalam bentuk teks, ya.\n"
    "Contoh: <code>hindia secukupnya</code>"
)

TOO_SHORT = "✍️ Kueri terlalu pendek. Ketik minimal 2 karakter, contoh: <code>tulus</code>."

TOO_LONG = "✂️ Kueri terlalu panjang (maks. 150 karakter). Coba persingkat judulnya."

QUEUED = "⏳ Audio lagu ini sedang diproses. Tunggu sebentar, ya!"
