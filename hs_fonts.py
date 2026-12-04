import struct
import zlib
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Optional, Tuple, Union

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

_ASSETS_DIR = Path(__file__).resolve().parent / "assets"
_FONTS_DIR = _ASSETS_DIR / "fonts"
_MANA_CRYSTAL_PATH = _ASSETS_DIR / "card_frames" / "materials" / "cost-crystal.png"


def _woff_to_ttf(woff_bytes: bytes) -> bytes:
    """Decode WOFF 1.0 font bytes into SFNT/TTF bytes in memory using stdlib struct+zlib."""
    if len(woff_bytes) < 44 or woff_bytes[:4] != b"wOFF":
        return woff_bytes
    _, flavor, _, num_tables, _, _ = struct.unpack_from(">4sIIHHI", woff_bytes, 0)
    search_range = 1
    entry_selector = 0
    while search_range * 2 <= num_tables:
        search_range *= 2
        entry_selector += 1
    search_range *= 16
    range_shift = num_tables * 16 - search_range
    header = struct.pack(
        ">IHHHH", flavor, num_tables, search_range, entry_selector, range_shift
    )

    entries = []
    pos = 44
    for _ in range(num_tables):
        tag, offset, comp_len, orig_len, checksum = struct.unpack_from(
            ">4sIIII", woff_bytes, pos
        )
        pos += 20
        raw = woff_bytes[offset : offset + comp_len]
        data = zlib.decompress(raw) if comp_len < orig_len else raw
        entries.append((tag, checksum, data))

    table_dir = bytearray()
    table_data = bytearray()
    data_offset = 12 + num_tables * 16
    for tag, checksum, data in entries:
        table_dir.extend(struct.pack(">4sIII", tag, checksum, data_offset, len(data)))
        table_data.extend(data)
        pad = (-len(data)) % 4
        if pad:
            table_data.extend(b"\x00" * pad)
        data_offset += len(data) + pad
    return bytes(header + table_dir + table_data)


@lru_cache(maxsize=8)
def _load_ttf_bytes(filename: str) -> Optional[bytes]:
    path = _FONTS_DIR / filename
    if not path.is_file():
        return None
    try:
        raw = path.read_bytes()
        return _woff_to_ttf(raw) if path.suffix.lower() == ".woff" else raw
    except (OSError, zlib.error, struct.error):
        return None


@lru_cache(maxsize=64)
def load_belwe_font(
    size: int, fallback_path: str = ""
) -> ImageFont.FreeTypeFont:
    """Load official Hearthstone Belwe Bold numeral font (used for mana/attack/health)."""
    data = _load_ttf_bytes("belwe-bold.ttf")
    if data:
        try:
            return ImageFont.truetype(BytesIO(data), size)
        except OSError:
            pass
    if fallback_path:
        return ImageFont.truetype(fallback_path, size)
    return ImageFont.load_default()


@lru_cache(maxsize=64)
def load_title_font(
    size: int, fallback_path: str = ""
) -> ImageFont.FreeTypeFont:
    """Load official Hearthstone zhCN GBJenLei (AR LisuGB) card title & tribe font."""
    data = _load_ttf_bytes("GBJenLei-Medium.woff")
    if data:
        try:
            return ImageFont.truetype(BytesIO(data), size)
        except OSError:
            pass
    if fallback_path:
        return ImageFont.truetype(fallback_path, size)
    return ImageFont.load_default()


@lru_cache(maxsize=64)
def load_body_font(
    size: int, fallback_path: str = ""
) -> ImageFont.FreeTypeFont:
    """Load official Hearthstone BlizzardGlobal card description font."""
    data = _load_ttf_bytes("BlizzardGlobal.woff")
    if data:
        try:
            return ImageFont.truetype(BytesIO(data), size)
        except OSError:
            pass
    if fallback_path:
        return ImageFont.truetype(fallback_path, size)
    return ImageFont.load_default()


@lru_cache(maxsize=16)
def load_mana_crystal(
    size: Optional[Tuple[int, int]] = None,
) -> Optional[Image.Image]:
    """Load the official faceted blue Hearthstone mana crystal sprite."""
    if not _MANA_CRYSTAL_PATH.is_file():
        return None
    try:
        with Image.open(_MANA_CRYSTAL_PATH) as src:
            img = src.convert("RGBA")
            # Gently brighten sapphire facets to match official hs.blizzard.cn/cards/ vibrancy.
            rgb = img.convert("RGB")
            rgb = ImageEnhance.Brightness(rgb).enhance(1.08)
            rgb = ImageEnhance.Contrast(rgb).enhance(1.06)
            img = rgb.convert("RGBA")
            img.putalpha(src.convert("RGBA").getchannel("A"))
            if size is not None and img.size != size:
                img = img.resize(size, Image.Resampling.LANCZOS)
            return img
    except (OSError, Image.DecompressionBombError):
        return None


def trim_artwork_letterbox(img: Image.Image) -> Image.Image:
    """Trim uniform white/black/flat letterbox borders (common in HearthstoneJSON 256x/512x art)."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    if w < 32 or h < 32:
        return rgb
    px = rgb.load()

    def _col_uniform(x: int, ref: Tuple[int, int, int]) -> bool:
        step = max(1, h // 48)
        for y in range(0, h, step):
            r, g, b = px[x, y]
            if abs(r - ref[0]) + abs(g - ref[1]) + abs(b - ref[2]) > 42:
                return False
        return True

    def _row_uniform(y: int, ref: Tuple[int, int, int]) -> bool:
        step = max(1, w // 48)
        for x in range(0, w, step):
            r, g, b = px[x, y]
            if abs(r - ref[0]) + abs(g - ref[1]) + abs(b - ref[2]) > 42:
                return False
        return True

    max_x = int(w * 0.28)
    max_y = int(h * 0.22)

    left = 0
    l_ref = px[0, h // 2]
    while left < max_x and _col_uniform(left, l_ref):
        left += 1

    right = w - 1
    r_ref = px[w - 1, h // 2]
    while (w - 1 - right) < max_x and _col_uniform(right, r_ref):
        right -= 1

    top = 0
    t_ref = px[w // 2, 0]
    while top < max_y and _row_uniform(top, t_ref):
        top += 1

    bottom = h - 1
    b_ref = px[w // 2, h - 1]
    while (h - 1 - bottom) < max_y and _row_uniform(bottom, b_ref):
        bottom -= 1

    if left > 2:
        left = min(left + 2, max_x)
    if right < w - 3:
        right = max(right - 2, w - 1 - max_x)
    if top > 2:
        top = min(top + 2, max_y)
    if bottom < h - 3:
        bottom = max(bottom - 2, h - 1 - max_y)

    if right - left >= int(w * 0.45) and bottom - top >= int(h * 0.45):
        return rgb.crop((left, top, right + 1, bottom + 1))
    return rgb


def draw_hs_stat_number(
    target: Union[ImageDraw.ImageDraw, Image.Image],
    cx: float,
    cy: float,
    value: object,
    size: int,
    *,
    stroke_width: int = 4,
    fill: str = "#ffffff",
    stroke_fill: str = "#000000",
    shadow_offset: Tuple[int, int] = (0, 2),
    soft_shadow: bool = False,
    soft_shadow_alpha: int = 115,
    soft_shadow_radius: float = 2.2,
    fallback_path: str = "",
):
    """Draw a Hearthstone Belwe Bold numeral optically centered by glyph ink bbox."""
    text = str(value)
    adj_size = int(round(size * 0.72)) if len(text) >= 2 else size
    font = load_belwe_font(adj_size, fallback_path)
    x0, y0, x1, y1 = font.getbbox(text)
    tx = cx - (x0 + x1) / 2.0
    ty = cy - (y0 + y1) / 2.0
    sx, sy = shadow_offset

    if isinstance(target, Image.Image):
        if soft_shadow and target.mode == "RGBA":
            pad = max(12, int(soft_shadow_radius * 4) + 6)
            gw = max(1, x1 - x0)
            gh = max(1, y1 - y0)
            tile = Image.new("RGBA", (gw + pad * 2, gh + pad * 2), (0, 0, 0, 0))
            td = ImageDraw.Draw(tile)
            td.text(
                (pad - x0, pad - y0),
                text,
                font=font,
                fill=(0, 0, 0, soft_shadow_alpha),
            )
            tile = tile.filter(ImageFilter.GaussianBlur(radius=soft_shadow_radius))
            ox = int(round(tx + x0 - pad + sx))
            oy = int(round(ty + y0 - pad + sy))
            target.alpha_composite(tile, (ox, oy))
        draw = ImageDraw.Draw(target)
        if not soft_shadow and (sx or sy):
            draw.text(
                (tx + sx, ty + sy),
                text,
                font=font,
                fill="#000000",
                stroke_width=stroke_width,
                stroke_fill="#000000",
            )
        draw.text(
            (tx, ty),
            text,
            font=font,
            fill=fill,
            stroke_width=stroke_width,
            stroke_fill=stroke_fill if stroke_width > 0 else None,
        )
        return

    draw = target
    if sx or sy:
        draw.text(
            (tx + sx, ty + sy),
            text,
            font=font,
            fill="#000000",
            stroke_width=stroke_width,
            stroke_fill="#000000",
        )
    draw.text(
        (tx, ty),
        text,
        font=font,
        fill=fill,
        stroke_width=stroke_width,
        stroke_fill=stroke_fill if stroke_width > 0 else None,
    )
