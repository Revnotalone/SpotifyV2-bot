# 🎧 Spotify Music Bot (Telegram)

Bot Telegram untuk mencari lagu langsung dari web player **open.spotify.com**:
ketik judul lagu/artis → tampil **10 lagu teratas + skor kecocokan (%)** → klik salah satu
tombol → bot mengunduh dan mengirim audionya sebagai file audio Telegram.

UI full inline button, banner animasi, loading & progress bar animasi, favorit, dan riwayat.

---

## ✨ Fitur

| Fitur | Detail |
|---|---|
| 🔍 Pencarian Spotify | Scraping web player `open.spotify.com` (Pathfinder GraphQL `searchDesktop`), top 10 track |
| 🎯 Skor kecocokan | 1–100% per lagu (lihat rumus di bawah) |
| 🎵 Audio langsung | Audio penuh via SoundCloud → scraper link Spotify (Spotimate) → Invidious → YouTube; tanpa cookies |
| 🖼️ Metadata lengkap | Judul, artis, album, durasi, cover sebagai thumbnail audio |
| 🎛️ Full tombol | 10 tombol lagu, kirim ulang, favorit, buka Spotify, cari lain, menu |
| 🧹 Menu anti-spam | Klik menu (Cari/Favorit/Riwayat/Bantuan/Tentang/Home) mengedit pesan yang sama, bukan mengirim menu baru berulang |
| ✨ Animasi | Banner GIF equalizer, loading bar saat mencari, progress unduhan real-time |
| ❤️ Favorit & 🕘 Riwayat | Disimpan di SQLite lokal, dengan pagination favorit |
| 📱 Responsif & bersih | Semua aksi lewat inline button; pesan status dihapus otomatis setelah audio terkirim |
| 🔐 Tanpa API key Spotify | Token anonim web player diambil otomatis (TOTP + client-token), refresh otomatis saat kedaluwarsa |

---

## 🚀 Instalasi

Butuh **Python 3.10+** (diuji di Python 3.14) dan koneksi internet.

```bash
cd spotify-telegram-bot
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp config.example.json config.json
# edit config.json → isi "bot_token" dari @BotFather
python main.py
```

Semua pengaturan (token, proxy, batas ukuran, dll.) **hanya** dibaca dari `config.json` —
tidak memakai environment variable sama sekali. Cukup edit file tersebut lalu jalankan bot.

> **ffmpeg** dipakai untuk me-remux m4a (DASH/HLS) menjadi M4A standar + faststart agar
> kompatibel di semua client Telegram. Jika `ffmpeg` sistem tidak ada, bot otomatis memakai
> binary bawaan paket `imageio-ffmpeg` (sudah ada di `requirements.txt`). Tanpa keduanya
> bot tetap jalan memakai m4a/mp3 apa adanya. Perbarui `yt-dlp` secara berkala:
> `pip install -U "yt-dlp[default]"`.
>
> **Cookies YouTube tidak wajib.** Bot tetap mendapat audio penuh tanpa cookies lewat
> fallback SoundCloud dan scraper link Spotify (Spotimate). Cookies hanya opsi tambahan
> jika ingin memprioritaskan YouTube (pasang JS runtime `node`/`deno` + isi
> `youtube_cookies_file` di `config.json`). Tanpa cookies, YouTube otomatis dicoba
> paling akhir supaya bot tidak tertahan bot-check.

### Bisa jalan di mana saja (bukan cuma Railway)

Bot hanya perlu Python 3.10+ dan koneksi keluar ke `api.telegram.org`, Spotify, dan sumber
audio. Tidak butuh domain, port masuk, webhook, atau environment variable. Semua
konfigurasi di `config.json`.

| Tempat | Cara jalan |
|---|---|
| VPS / Linux | `python main.py` atau systemd (contoh di atas) |
| Railway / Render / Fly / PaaS | pakai `nixpacks.toml` atau `Dockerfile` yang disertakan |
| Docker (VPS/NAS/lokal) | `docker build -t spotify-bot . && docker run -d --name spotify-bot --restart unless-stopped -v "$PWD/config.json:/app/config.json:ro" spotify-bot` |
| Termux (Android) | `pkg install python ffmpeg && pip install -r requirements.txt && python main.py` |
| Windows / macOS | install Python 3.10+, `pip install -r requirements.txt`, lalu `python main.py` |

`Dockerfile` sudah menyertakan ffmpeg, dan `imageio-ffmpeg` di `requirements.txt` menjadi
cadangan kalau binary ffmpeg sistem tidak ada. Node.js hanya opsional untuk YouTube.
Tanpa cookies pun bot tetap berjalan penuh memakai SoundCloud + Spotimate.

### Multi-user & performa

- Setiap chat/user punya state FSM, riwayat, dan favorit sendiri di SQLite (WAL).
- Update Telegram diproses konkuren; unduhan dibatasi `max_concurrent_downloads` (default 6)
  dan tiap user dibatasi `max_concurrent_per_user` (default 2) agar adil untuk banyak user.
- Klik lagu yang sama berulang di chat yang sama di-dedup lewat kunci `(chat_id, track_id)`.
- Kueri SoundCloud berhenti di kueri pertama kalau kandidat sudah kuat (durasi dekat +
  skor tinggi) sehingga proses lebih cepat.
- Folder sementara `track_*` dibersihkan setelah kirim/gagal dan saat start;
  `bot.log` dirotasi otomatis (5 MB × 3 file) supaya tidak menumpuk.

### Termux (Android)

```bash
pkg install python ffmpeg
pip install -r requirements.txt
cp config.example.json config.json   # isi bot_token
python main.py
```

### Systemd (VPS/Linux)

```ini
# /etc/systemd/system/spotify-bot.service
[Unit]
Description=Spotify Telegram Bot
After=network-online.target

[Service]
WorkingDirectory=/opt/spotify-telegram-bot
ExecStart=/opt/spotify-telegram-bot/.venv/bin/python main.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now spotify-bot
journalctl -u spotify-bot -f
```

---

## ⚙️ Konfigurasi (`config.json`)

| Key | Default | Keterangan |
|---|---|---|
| `bot_token` | — | Token bot dari @BotFather (wajib diisi di `config.json`) |
| `proxy` | `""` | Proxy HTTP/SOCKS opsional, contoh `http://127.0.0.1:8080` |
| `max_audio_mb` | `48` | Batas ukuran file audio (MB); di atas batas → coba sumber lain |
| `search_limit` | `10` | Jumlah hasil teratas (1–50) |
| `search_cache_ttl` | `600` | Cache hasil pencarian (detik) |
| `download_timeout` | `180` | Timeout unduhan (detik) |
| `upload_timeout` | `300` | Timeout upload audio ke Telegram (detik). File > 5 MB otomatis dikompres ke 128 kbps agar upload tidak timeout |
| `max_concurrent_downloads` | `6` | Jumlah unduhan bersamaan untuk semua user (semakin tinggi = semakin responsif untuk banyak user) |
| `max_concurrent_per_user` | `2` | Batas unduhan bersamaan per user supaya satu user tidak menghabiskan antrean user lain |
| `temp_dir` | `data/tmp` | Folder sementara file audio |
| `db_path` | `data/spotify_bot.db` | Database SQLite favorit, riwayat, cache track |
| `allow_preview` | `false` | `false` = hanya kirim audio penuh; jika semua sumber gagal, bot menampilkan pesan + tombol preview manual. `true` = izinkan fallback preview 30 detik otomatis |
| `invidious_fallback` | `true` | Coba instance Invidious publik sebagai cadangan terakhir sebelum menyerah |
| `youtube_cookies_file` | `""` | **Opsional, boleh kosong.** Path `cookies.txt` YouTube; tanpa ini pun audio penuh tetap jalan via SoundCloud + Spotimate. Alias lama `cookies_file` didukung |
| `youtube_cookies_from_browser` | `""` | **Opsional, boleh kosong.** Ambil cookies dari browser lokal, mis. `chrome`, `firefox` |

`config.json` otomatis dibuat dari `config.example.json` saat pertama kali dijalankan
jika belum ada. `bot.log` menyimpan log di folder proyek.

---

## 📱 Cara Pakai

1. `/start` → menu utama dengan banner animasi.
2. Ketik nama lagu/artis langsung di chat — contoh: `hindia secukupnya`.
3. Bot menampilkan pesan **Hasil Pencarian** berisi 10 lagu teratas + skor kecocokan.
   Klik tombol lagu → progress unduhan beranimasi → file audio terkirim.
4. Di pesan audio ada tombol:
   - **🔁 Kirim Ulang** — unduh & kirim ulang lagu yang sama
   - **❤️ Favorit / 💔 Hapus Favorit** — simpan/hapus dari favorit
   - **🔗 Spotify** — buka track di Spotify
   - **🔍 Cari Lain** — mulai pencarian baru
   - **🏠 Menu Utama**
5. Perintah: `/start`, `/search [kueri]`, `/favorit`, `/riwayat`, `/bantuan`, `/tentang`, `/cancel`.

Menu utama: **🔍 Cari Lagu**, **❤️ Favorit**, **🕘 Riwayat**, **❓ Bantuan**, **ℹ️ Tentang**.

---

## 🧠 Cara Kerja

### 1. Pencarian Spotify (scraping)

Tidak memakai Spotify Developer API resmi, jadi **tidak perlu client ID/secret**:

1. `GET https://open.spotify.com/api/server-time` → waktu server.
2. `GET https://open.spotify.com/api/token?reason=init&productType=web-player&totp=…&totpServer=…&totpVer=61`
   → `accessToken` anonim. TOTP dihitung dari secret yang di-deobfuscate persis seperti
   bundle web-player Spotify (`services/spotify.py: _derive_totp_secret`, `_totp`).
3. `POST https://clienttoken.spotify.com/v1/clienttoken` → `client-token`.
4. `POST https://api-partner.spotify.com/pathfinder/v2/query` dengan persisted query
   `searchDesktop` (sha256 `dd4baf2c…a40bc`) dan variabel
   `searchTerm`, `limit=10`, `sectionFilters=["GENERIC"]`.
5. Respons `data.searchV2.tracksV2.items` diparse menjadi `Track` (id, judul, artis,
   album, cover 640px, durasi, explicit).
6. Token & client-token di-cache di memori; kalau request dapat `401/403` bot refresh
   otomatis lalu mengulang. Hasil pencarian di-cache `search_cache_ttl` detik.

> Jika Spotify suatu saat mengganti hash persisted query / versi TOTP, perbarui konstanta
> `_SEARCH_HASH`, `_TOTP_VERSION`, `_TOTP_RAW_SECRET`, `_CLIENT_VERSION` di bagian atas
> `services/spotify.py`.

### 2. Skor kecocokan

`services/matcher.py: accuracy(query, title, artists)` menghasilkan 1–100%:

| Komponen | Bobot | Arti |
|---|---|---|
| Cakupan kata kunci | 50% | Persentase kata kueri yang ada di judul + artis (fuzzy ≥ 0.86) |
| Kemiripan judul | 30% | `SequenceMatcher` antara kueri (token artis dibuang) dan judul |
| Cakupan judul | 20% | Persentase kata judul yang muncul di kueri |

Judul yang persis sama dengan kueri (atau `judul artis`) langsung **100%**.
Urutan hasil mengikuti ranking Spotify; skor hanya ditampilkan sebagai indikator.

### 3. Pengambilan audio

`services/downloader.py` + `services/linkdownloader.py`:

0. **Urutan sumber:** jika cookies YouTube diisi → YouTube dulu; jika kosong (default)
   → SoundCloud → Spotimate → Invidious → YouTube di akhir. Cookies tidak dibutuhkan
   sama sekali untuk SoundCloud/Spotimate.
1. **SoundCloud** — cari dengan 3 variasi kueri: `judul + artis utama`,
   `judul + semua artis`, dan `judul` saja. Ini penting karena kueri yang menyertakan
   semua artis (dengan koma) sering hanya mengembalikan teaser 30 detik. Contoh:
   `empty.` oleh Nereus Alvin, Revolt Belabuana — kueri `empty. Nereus Alvin`
   menemukan upload penuh 249.9 dtk.
2. **Scraper link Spotify (Spotimate)** — fallback utama, tanpa cookies:
   bot mengirim URL `https://open.spotify.com/track/<id>` ke `https://spotimate.app`
   (`/api/userverify` → `/action` → `/action/track` → unduh `dl.spotimate.app`),
   lalu memverifikasi durasi file MP3 dengan ffmpeg sebelum dikirim. Hasilnya audio
   penuh 320 kbps. Spotdown (`https://spotdown.org/en3`) memakai Cloudflare Turnstile
   sehingga tidak bisa dipanggil murni via HTTP; Spotimate dipilih karena alurnya HTTP
   biasa dan sudah diuji penuh (4:10 → 10 MB MP3 ~7 detik).
3. **Invidious** — instance publik YouTube sebagai cadangan terakhir (opsional,
   `invidious_fallback: true`).
4. **YouTube** — `yt-dlp` `extract_flat` cari kandidat dengan 2 variasi kueri
   (`judul + artis utama`, `judul + semua artis`), pilih skor terbaik berdasarkan
   kemiripan judul+artis, kecocokan durasi dengan Spotify, dan penalti untuk
   karaoke/cover/live/slowed. Kandidat dengan durasi di luar toleransi 18% (min. 18 dtk)
   ditolak — klip 30 detik tidak pernah lolos sebagai audio penuh. Jika kena
   bot-check, sumber YouTube langsung dilewati (tidak dicoba berulang per kandidat).
5. **Preview resmi 30 detik** — hanya jika `allow_preview` bernilai `true`, atau
   pengguna menekan tombol **🎧 Preview 30 dtk** di pesan gagal. Tanpa itu, bot tidak
   akan mengirim preview diam-diam. Sumber preview: embed Spotify
   (`audioPreview.url`) → Deezer API → iTunes Search API.

### Audio penuh vs preview 30 detik

Bot hanya mengirim preview 30 detik jika `allow_preview: true` **dan** semua sumber
audio penuh (YouTube, SoundCloud, Spotimate, Invidious) gagal; secara default
(`allow_preview: false`) bot menampilkan pesan gagal + tombol **🔁 Coba Lagi** dan
**🎧 Preview 30 dtk**. Penyebab audio penuh gagal:

1. **YouTube menolak dengan "Sign in to confirm you're not a bot"** — normal dari IP
   VPS/datacenter. **Bukan masalah** karena bot otomatis memakai SoundCloud dan
   Spotimate tanpa cookies. Cookies hanya opsi bila ingin YouTube jadi sumber utama.
2. **SoundCloud hanya punya klip 30 detik** — kandidat ditolak oleh `duration_ok()`;
   bot lanjut ke Spotimate, bukan mengirim teaser sebagai audio penuh.
3. **Spotimate gagal / rate limit** — bot mencatat alasannya di pesan error dan log,
   lalu mencoba Invidious. Coba lagi beberapa saat kemudian.
4. **Proxy** — jika memakai `proxy` di `config.json`, pastikan proxy juga bisa mengakses
   SoundCloud/Spotimate (bot sudah meneruskannya ke yt-dlp, httpx, dan preview).

Cek `bot.log`: error `yt-dlp` sekarang dicatat (tidak lagi disembunyikan), misalnya
`Sign in to confirm you're not a bot` atau `No supported JavaScript runtime`.

File `m4a`/`mp3` dikirim via `sendAudio` dengan cover (JPEG ≤ 320px, ≤ 190 KB), judul,
artis, durasi, caption HTML, dan inline keyboard. Folder sementara dibersihkan setelah
pengiriman.

### 4. Penyimpanan

SQLite (`data/spotify_bot.db`):
- `tracks` — cache metadata track (dipakai tombol lama & favorit)
- `favorites` — per user + waktu simpan
- `history` — per user, 10 terakhir ditampilkan (dedup per kueri), maks. 100 baris/user

---

## 🗂️ Struktur Proyek

```
spotify-telegram-bot/
├── main.py                  # entrypoint, polling, logging, graceful shutdown
├── config.example.json
├── requirements.txt
├── bot/
│   ├── animations.py        # loop animasi edit pesan + retry-after handling
│   ├── handlers.py          # command, text, callback, alur cari & kirim audio
│   ├── keyboards.py         # semua inline keyboard
│   └── texts.py             # template HTML, caption, animasi frame
├── core/
│   ├── config.py            # pembaca config.json
│   └── db.py                # SQLite tracks/favorites/history
├── services/
│   ├── banner.py            # generator banner.gif animasi (Pillow)
│   ├── downloader.py        # yt-dlp YouTube/SoundCloud + preview fallback + thumbnail
│   ├── matcher.py           # normalisasi, skor akurasi, skor kandidat audio
│   ├── models.py            # Track, SearchHit, SearchResult
│   └── spotify.py           # token TOTP, client-token, Pathfinder search, embed
├── tests/
│   ├── test_matcher.py      # unit test (tanpa jaringan)
│   └── smoke_live.py        # cek live: search + opsional --download
├── assets/                  # banner.gif & banner.png (auto-generate saat start)
└── data/                    # SQLite, temp, (ignored)
```

---

## 🧪 Uji Coba

```bash
# unit test tanpa jaringan
python -m unittest tests.test_matcher -v

# cek scraping live (10 hasil + akurasi)
python tests/smoke_live.py "hindia secukupnya"

# cek scraping + unduh audio penuh
python tests/smoke_live.py "hindia secukupnya" --download
```

---

## 🛠️ Troubleshooting

| Gejala | Penyebab & solusi |
|---|---|
| `Bot token belum diisi` | Edit `config.json` dan isi `bot_token` |
| Pesan "Pencarian gagal" | Koneksi ke Spotify terblokir / token gagal; cek log, coba lagi, atau set `proxy` |
| "Audio penuh gagal diambil" | SoundCloud + Spotimate + Invidious gagal; coba lagi atau set `proxy`. Cookies tidak wajib |
| Audio hanya 30 detik | Hanya terjadi jika `allow_preview: true` atau kamu menekan tombol preview. Default bot menolak klip 30 detik dan mencari audio penuh |
| File terlalu besar | Turunkan/naikkan `max_audio_mb` sesuai batas Telegram (maks. 50 MB) |
| Error parsing HTML Telegram | Judul mengandung karakter aneh — semua teks sudah di-escape; laporkan isi log |
| Bot tidak merespons | Pastikan proses jalan, token benar, dan tidak ada instance lain dengan token sama |
| Pencarian lambat pertama kali | Pengambilan token + client-token pertama (~1–2 detik); setelah itu di-cache |

Log lengkap ada di `bot.log` dan stdout.
