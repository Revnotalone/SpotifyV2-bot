from __future__ import annotations

import math
import logging
from pathlib import Path

log = logging.getLogger("banner")

_FONT_BOLD = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/data/data/com.termux/files/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)
_FONT_REG = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/data/data/com.termux/files/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)


def _load_font(size: int, bold: bool = False):
    from PIL import ImageFont

    for path in (_FONT_BOLD if bold else _FONT_REG):
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _lerp(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def _background(width: int, height: int):
    from PIL import Image, ImageDraw, ImageFilter

    img = Image.new("RGB", (width, height), (7, 14, 12))
    px = img.load()
    top = (7, 13, 12)
    bottom = (10, 30, 21)
    for y in range(height):
        color = _lerp(top, bottom, y / max(1, height - 1))
        for x in range(width):
            px[x, y] = color

    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    # Pijar hijau Spotify di kanan atas.
    gd.ellipse((width - 330, -230, width + 90, 190), fill=(29, 185, 84, 120))
    # Pijar cyan halus di kiri bawah.
    gd.ellipse((-170, height - 170, 190, height + 170), fill=(22, 120, 106, 70))
    glow = glow.filter(ImageFilter.GaussianBlur(85))
    img = Image.alpha_composite(img.convert("RGBA"), glow).convert("RGB")

    draw = ImageDraw.Draw(img, "RGBA")
    # Grid halus.
    for x in range(0, width, 40):
        draw.line((x, 0, x, height), fill=(255, 255, 255, 6), width=1)
    for y in range(0, height, 40):
        draw.line((0, y, width, y), fill=(255, 255, 255, 6), width=1)
    return img


def generate_banner(assets_dir: Path) -> Path | None:
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        log.warning("Pillow tidak terpasang; banner animasi dilewati")
        return None

    assets_dir.mkdir(parents=True, exist_ok=True)
    gif_path = assets_dir / "banner.gif"
    png_path = assets_dir / "banner.png"

    width, height = 600, 300
    frames = 18
    base = _background(width, height)
    title_font = _load_font(58, bold=True)
    sub_font = _load_font(19)
    pill_font = _load_font(14, bold=True)
    small_font = _load_font(13)

    # Bar equalizer di bagian bawah.
    bar_count = 38
    bar_left, bar_right = 44, width - 44
    bar_gap = 4
    bar_w = (bar_right - bar_left - bar_gap * (bar_count - 1)) / bar_count
    base_y = height - 34
    max_bar = 58

    images = []
    for frame in range(frames):
        img = base.copy()
        draw = ImageDraw.Draw(img, "RGBA")
        phase = frame / frames * math.tau

        # Pita kecil "SPOTIFY BOT" di kiri atas.
        draw.rounded_rectangle((44, 28, 176, 56), radius=14, fill=(29, 185, 84, 40),
                               outline=(29, 185, 84, 130), width=1)
        dot_alpha = int(150 + 90 * (0.5 + 0.5 * math.sin(phase * 2)))
        draw.ellipse((55, 37, 65, 47), fill=(30, 215, 96, dot_alpha))
        draw.text((72, 34), "SPOTIFY BOT", font=pill_font, fill=(158, 240, 190, 255))

        draw.text((42, 66), "Spotify Bot", font=title_font, fill=(246, 250, 248, 255))
        draw.text((46, 140), "Ketik lagu  ·  Pilih  ·  Dengar audio",
                  font=sub_font, fill=(176, 205, 191, 255))

        # Equalizer animatif.
        for i in range(bar_count):
            wave1 = 0.5 + 0.5 * math.sin(phase * 2 + i * 0.38)
            wave2 = 0.5 + 0.5 * math.sin(phase * 3 - i * 0.21 + 1.2)
            level = 0.22 + 0.55 * wave1 + 0.23 * wave2
            bar_h = max(5, int(max_bar * level))
            x0 = bar_left + i * (bar_w + bar_gap)
            x1 = x0 + bar_w
            t = i / max(1, bar_count - 1)
            color = _lerp((29, 185, 84), (46, 230, 168), t)
            alpha = 150 + int(105 * (bar_h / max_bar))
            radius = max(2, int(bar_w / 2))
            draw.rounded_rectangle(
                (x0, base_y - bar_h, x1, base_y),
                radius=radius,
                fill=(*color, alpha),
            )

        draw.text((46, height - 22), "10 hasil teratas  •  akurasi  •  audio langsung",
                  font=small_font, fill=(130, 158, 145, 255))
        images.append(img)

    try:
        frames_rgb = [im.convert("RGB") for im in images]
        # Simpan PNG statis juga sebagai fallback.
        frames_rgb[0].save(png_path, format="PNG", optimize=True)
        pal_frames = [
            im.quantize(colors=192, method=Image.Quantize.MEDIANCUT)
            for im in frames_rgb
        ]
        pal_frames[0].save(
            gif_path,
            format="GIF",
            save_all=True,
            append_images=pal_frames[1:],
            duration=85,
            loop=0,
            optimize=True,
            disposal=2,
        )
        log.info("banner dibuat: %s (%.1f KB)", gif_path.name, gif_path.stat().st_size / 1024)
        return gif_path
    except Exception as exc:  # noqa: BLE001
        log.warning("gagal membuat banner: %s", exc)
        return png_path if png_path.exists() else None


def ensure_banner(assets_dir: Path) -> Path | None:
    gif_path = assets_dir / "banner.gif"
    if gif_path.exists() and gif_path.stat().st_size > 2000:
        return gif_path
    png_path = assets_dir / "banner.png"
    if png_path.exists() and png_path.stat().st_size > 2000:
        return png_path
    return generate_banner(assets_dir)
