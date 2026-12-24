from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

_NON_WORD = re.compile(r"[^\w\s]+", re.UNICODE)
_SPACES = re.compile(r"\s+")

# Kata yang tidak membawa informasi judul saat dibandingkan.
_STOP_TOKENS = {
    "feat", "ft", "featuring", "with", "the", "a", "an", "and", "dan",
    "official", "video", "audio", "lyrics", "lyric", "music", "mv", "hd", "4k",
}


def normalize_text(value: str) -> str:
    """Huruf kecil, tanpa diakritik, tanda baca jadi spasi, spasi dirapikan."""
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = value.lower().replace("&", " and ")
    value = _NON_WORD.sub(" ", value)
    return _SPACES.sub(" ", value).strip()


def tokenize(value: str) -> list[str]:
    return [tok for tok in normalize_text(value).split() if tok]


def _fuzzy_present(token: str, pool: set[str]) -> bool:
    if token in pool:
        return True
    if len(token) < 4:
        return False
    for candidate in pool:
        if abs(len(candidate) - len(token)) > 2:
            continue
        if SequenceMatcher(None, token, candidate).ratio() >= 0.86:
            return True
    return False


def accuracy(query: str, title: str, artists: str) -> int:
    """Skor kecocokan 1-100 antara kueri pengguna dan satu track Spotify.

    Komponen:
      - 50% cakupan kata kunci kueri di judul + artis
      - 30% kemiripan karakter judul (token artis dibuang dari kueri)
      - 20% cakupan kata judul yang muncul di kueri
    """
    q = normalize_text(query)
    t = normalize_text(title)
    a = normalize_text(artists)
    if not q or not t:
        return 1

    combined_full = normalize_text(f"{title} {artists}")
    if q == t or q == combined_full:
        return 100

    q_tokens = [tok for tok in q.split() if tok]
    t_tokens = [tok for tok in t.split() if tok]
    a_tokens = [tok for tok in a.split() if tok]
    if not q_tokens or not t_tokens:
        return 1

    combined: set[str] = set(t_tokens) | set(a_tokens)
    a_set = set(a_tokens)

    # Cakupan kueri: berapa banyak kata kueri yang ada di judul/artis.
    meaningful_q = [tok for tok in q_tokens if tok not in _STOP_TOKENS] or q_tokens
    matched_q = sum(1 for tok in meaningful_q if _fuzzy_present(tok, combined))
    coverage = matched_q / len(meaningful_q)

    # Kueri tanpa token artis -> bandingkan dengan judul saja.
    q_wo_artist = [tok for tok in meaningful_q if tok not in a_set]
    q_for_title = " ".join(q_wo_artist) if q_wo_artist else " ".join(meaningful_q)
    title_ratio = SequenceMatcher(None, q_for_title, t).ratio()

    # Berapa banyak kata judul yang terserap kueri.
    q_set = set(meaningful_q)
    matched_t = sum(1 for tok in t_tokens if _fuzzy_present(tok, q_set))
    title_coverage = matched_t / len(t_tokens)

    score = 0.50 * coverage + 0.30 * title_ratio + 0.20 * title_coverage
    return max(1, min(100, round(score * 100)))


_BAD_HINTS = (
    "karaoke", "instrumental", "cover", "slowed", "reverb", "nightcore",
    "8d", "sped up", "speed up", "lofi", "lo-fi", "ringtone", "reaction",
    "live", "concert", "mashup", "tribute", "parody", "lyrics", "lyric",
)


def duration_ok(target_s: float | None, candidate_s: float | None) -> bool:
    """Tolak teaser/preview 30 detik saat lagu target jauh lebih panjang.

    Toleransi: 18% durasi target (minimal 18 detik). Untuk lagu pendek (< 45s)
    toleransinya 20 detik. Kandidat tanpa durasi dianggap belum bisa diverifikasi
    (diizinkan, nanti dicek lagi setelah info unduhan didapat).
    """
    if not candidate_s or candidate_s <= 0:
        return True
    if not target_s or target_s <= 0:
        return True
    target = float(target_s)
    candidate = float(candidate_s)
    if target < 45.0:
        return abs(candidate - target) <= 20.0
    return abs(candidate - target) <= max(18.0, target * 0.18)


def duration_plausible(
    track_duration_s: float, candidate_duration_s: float | None
) -> bool:
    """True bila durasi kandidat cukup dekat dengan durasi track Spotify.

    Menolak klip pendek/preview (mis. upload SoundCloud 30 detik) dan video
    yang jauh lebih panjang (mix/compilation) agar tidak dikirim sebagai
    audio penuh.
    """
    if not candidate_duration_s or not track_duration_s:
        return True
    target = float(track_duration_s)
    cand = float(candidate_duration_s)
    if target <= 0 or cand <= 0:
        return True
    # Klip/terpotong: minimal 70% durasi target dan selisih tidak > 20 detik.
    if cand < target * 0.7 and target - cand > 20:
        return False
    # Terlalu panjang: kompilasi/mix.
    if cand > max(target * 1.6, target + 120):
        return False
    return True


def candidate_score(
    track_title: str,
    track_artists: str,
    track_duration_s: float,
    candidate_title: str,
    candidate_duration_s: float | None,
    candidate_channel: str = "",
) -> float:
    """Pilih hasil pencarian audio (YouTube/SoundCloud) yang paling cocok."""
    c_title = normalize_text(candidate_title)
    t_title = normalize_text(track_title)
    t_artist = normalize_text(track_artists)
    if not c_title:
        return -1.0

    acc = accuracy(f"{track_title} {track_artists}", candidate_title, "")
    base = 0.55 * (acc / 100.0)

    # Kemiripan judul kandidat dengan "judul artis".
    full_ratio = SequenceMatcher(None, normalize_text(f"{track_title} {track_artists}"), c_title).ratio()
    base += 0.25 * full_ratio

    channel_norm = normalize_text(candidate_channel)
    cand_tokens = set(c_title.split()) | set(channel_norm.split())
    artist_tokens = [tok for tok in t_artist.split() if tok not in _STOP_TOKENS]
    if artist_tokens:
        found = sum(1 for tok in artist_tokens if _fuzzy_present(tok, cand_tokens))
        base += 0.20 * (found / len(artist_tokens))
        # Channel resmi / Topic (auto-generated) lebih diutamakan.
        if channel_norm and any(_fuzzy_present(tok, set(channel_norm.split())) for tok in artist_tokens):
            base += 0.20
        if "topic" in channel_norm or "official" in channel_norm:
            base += 0.10

    if candidate_duration_s and track_duration_s:
        diff = abs(float(candidate_duration_s) - track_duration_s)
        base -= min(diff, 120.0) / 120.0 * 0.35

    for hint in _BAD_HINTS:
        in_track = hint in normalize_text(track_title)
        if hint in c_title and not in_track:
            base -= 0.12

    return base
