import math
import re
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from .hs_fonts import (
    draw_hs_stat_number,
    load_body_font,
    load_mana_crystal,
    load_title_font,
)
from .render import fit_text, font_path

_ASSETS_ROOT = Path(__file__).resolve().parent / "assets" / "card_frames"

_CLASS_SLUG = {
    "DEATHKNIGHT": "deathknight",
    "DEMONHUNTER": "demonhunter",
    "DRUID": "druid",
    "HUNTER": "hunter",
    "MAGE": "mage",
    "NEUTRAL": "neutral",
    "PALADIN": "paladin",
    "PRIEST": "priest",
    "ROGUE": "rogue",
    "SHAMAN": "shaman",
    "WARLOCK": "warlock",
    "WARRIOR": "warrior",
}

_TYPE_SLUG = {
    "MINION": "minion",
    "SPELL": "spell",
    "WEAPON": "weapon",
    "HERO": "hero",
    "LOCATION": "location",
}

_RARITY_SLUG = {
    "COMMON": "common",
    "RARE": "rare",
    "EPIC": "epic",
    "LEGENDARY": "legendary",
}

# Canvas space for one official-proportion Hearthstone card (x center = 270, y_shift = 24).
_CARD_W = 540
_CARD_H = 696
_CX = 270
_Y_SHIFT = 24


@dataclass(frozen=True)
class DiyCardSpec:
    name: str
    card_class: str = "NEUTRAL"
    card_type: str = "MINION"
    rarity: str = "LEGENDARY"
    cost: int = 3
    attack: Optional[int] = 3
    health: Optional[int] = 3
    race: str = ""
    text: str = ""
    flavor: str = ""


@dataclass(frozen=True)
class DiyCardReview:
    score: int
    verdict_tag: str
    comment: str


@lru_cache(maxsize=80)
def _load_asset(rel_path: str) -> Optional[Image.Image]:
    path = _ASSETS_ROOT / rel_path
    if not path.is_file():
        return None
    try:
        with Image.open(path) as im:
            return im.convert("RGBA")
    except (OSError, Image.DecompressionBombError):
        return None


def _paste_centered(canvas: Image.Image, sprite: Optional[Image.Image], dx: float, top: float):
    if sprite is None:
        return
    x = int(round(_CX - sprite.width / 2 + dx))
    y = int(round(top + _Y_SHIFT))
    canvas.alpha_composite(sprite, (x, y))


@lru_cache(maxsize=16)
def _portrait_hole_mask(card_type_slug: str, class_slug: str) -> Tuple[Image.Image, Tuple[int, int, int, int]]:
    """Compute pixel-accurate interior portrait mask via exterior alpha floodfill on the frame."""
    frame = _load_asset(f"frames/{card_type_slug}/{class_slug}.png")
    if frame is None:
        mask = Image.new("L", (_CARD_W, _CARD_H), 0)
        ImageDraw.Draw(mask).ellipse((120, 70, 420, 410), fill=255)
        return mask, (120, 70, 420, 410)

    # Composite frame at its exact card canvas location (dx=0, top=-20).
    layer = Image.new("RGBA", (_CARD_W, _CARD_H), (0, 0, 0, 0))
    _paste_centered(layer, frame, 0, -20)
    alpha = layer.getchannel("A")
    px = alpha.load()

    # 4-connected BFS from all 4 canvas edges over transparent pixels (alpha < 120).
    exterior = bytearray(_CARD_W * _CARD_H)
    q: deque = deque()

    def _push(x: int, y: int):
        idx = y * _CARD_W + x
        if not exterior[idx] and px[x, y] < 120:
            exterior[idx] = 1
            q.append((x, y))

    for x in range(_CARD_W):
        _push(x, 0)
        _push(x, _CARD_H - 1)
    for y in range(_CARD_H):
        _push(0, y)
        _push(_CARD_W - 1, y)

    while q:
        x, y = q.popleft()
        if x > 0:
            _push(x - 1, y)
        if x + 1 < _CARD_W:
            _push(x + 1, y)
        if y > 0:
            _push(x, y - 1)
        if y + 1 < _CARD_H:
            _push(x, y + 1)

    # Interior pixels in the upper artwork half (y <= 425) form the exact portrait clip region.
    mask = Image.new("L", (_CARD_W, _CARD_H), 0)
    mpx = mask.load()
    min_x, min_y, max_x, max_y = _CARD_W, _CARD_H, 0, 0
    hole_min_x, hole_min_y, hole_max_x, hole_max_y = _CARD_W, _CARD_H, 0, 0
    y_cutoff = 425 if card_type_slug != "location" else 430

    for y in range(20, y_cutoff):
        row_off = y * _CARD_W
        for x in range(40, _CARD_W - 40):
            if not exterior[row_off + x]:
                mpx[x, y] = 255
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
                if px[x, y] < 60:
                    if x < hole_min_x:
                        hole_min_x = x
                    if x > hole_max_x:
                        hole_max_x = x
                    if y < hole_min_y:
                        hole_min_y = y
                    if y > hole_max_y:
                        hole_max_y = y

    if hole_max_x > hole_min_x and hole_max_y > hole_min_y:
        # Pad 16px around the visible hole so anti-aliased frame borders have full art underneath.
        bbox = (
            max(0, hole_min_x - 16),
            max(0, hole_min_y - 16),
            min(_CARD_W, hole_max_x + 16),
            min(_CARD_H, hole_max_y + 16),
        )
    elif max_x > min_x and max_y > min_y:
        bbox = (min_x, min_y, max_x, max_y)
    else:
        bbox = (120, 70, 420, 410)
    return mask, bbox


def _trim_letterbox(img: Image.Image) -> Image.Image:
    """Trim uniform white/black/flat letterbox borders (common in 512px Hearthstone art)."""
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


def _clean_flavor(raw: str) -> str:
    text = raw.strip()
    while len(text) >= 2 and (
        (text[0] == "「" and text[-1] == "」")
        or (text[0] == "『" and text[-1] == "』")
        or (text[0] == '"' and text[-1] == '"')
        or (text[0] == "“" and text[-1] == "”")
    ):
        text = text[1:-1].strip()
    return text


_NO_LINE_START = set("。，、！？；：）」』》】.,!?;:)")


def _wrap_rich_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_lines: int = 6,
) -> List[List[Tuple[str, bool]]]:
    """Wrap text containing **bold** spans into lines of (segment, is_bold)."""
    tokens: List[Tuple[str, bool]] = []
    parts = re.split(r"(\*\*[^*]+\*\*)", text.replace("\r\n", "\n"))
    for part in parts:
        if not part:
            continue
        is_bold = part.startswith("**") and part.endswith("**") and len(part) > 4
        body = part[2:-2] if is_bold else part
        for ch in body:
            tokens.append((ch, is_bold))

    lines: List[List[Tuple[str, bool]]] = []
    cur: List[Tuple[str, bool]] = []
    cur_text = ""

    def flush():
        nonlocal cur, cur_text
        if cur:
            merged: List[Tuple[str, bool]] = []
            for ch, b in cur:
                if merged and merged[-1][1] == b:
                    merged[-1] = (merged[-1][0] + ch, b)
                else:
                    merged.append((ch, b))
            lines.append(merged)
        cur = []
        cur_text = ""

    for ch, is_bold in tokens:
        if ch == "\n":
            flush()
            if len(lines) >= max_lines:
                break
            continue
        if draw.textlength(cur_text + ch, font=font) > max_width and cur:
            # Avoid starting the next line with an orphan closing punctuation mark.
            if ch in _NO_LINE_START and draw.textlength(cur_text + ch, font=font) <= max_width + font.size * 0.7:
                cur.append((ch, is_bold))
                cur_text += ch
                flush()
                if len(lines) >= max_lines:
                    break
                continue
            flush()
            if len(lines) >= max_lines:
                break
            if ch == " ":
                continue
        cur.append((ch, is_bold))
        cur_text += ch

    if cur and len(lines) < max_lines:
        flush()
    return lines[:max_lines]


def _wrap_plain(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_lines: int = 5,
) -> List[str]:
    lines: List[str] = []
    for para in text.replace("\r\n", "\n").splitlines():
        cur = ""
        for ch in para.strip():
            if draw.textlength(cur + ch, font=font) > max_width and cur:
                lines.append(cur)
                if len(lines) >= max_lines:
                    return lines
                cur = ch
            else:
                cur += ch
        if cur:
            lines.append(cur)
            if len(lines) >= max_lines:
                return lines
    return lines[:max_lines]


def _draw_ribbon_title(
    canvas: Image.Image,
    title: str,
    fp: str,
    *,
    center_x: float,
    base_y: float,
    max_width: float,
    curve_mode: str,
):
    """Draw Hearthstone card title with authentic gentle ribbon curve & crisp black stroke."""
    text = title.strip()[:18]
    if not text:
        return

    scratch = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    font_size = 34
    while font_size > 20:
        f = load_title_font(font_size, fp)
        if scratch.textlength(text, font=f) <= max_width:
            break
        font_size -= 2
    font = load_title_font(font_size, fp)

    if curve_mode == "flat":
        draw = ImageDraw.Draw(canvas)
        fit_t = fit_text(draw, text, font, int(max_width))
        draw.text(
            (center_x, base_y + 2),
            fit_t,
            font=font,
            anchor="mm",
            fill="#000000",
            stroke_width=2,
            stroke_fill="#000000",
        )
        draw.text(
            (center_x, base_y),
            fit_t,
            font=font,
            anchor="mm",
            fill="#ffffff",
            stroke_width=2,
            stroke_fill="#000000",
        )
        return

    # Measure individual character widths for smooth spacing along the ribbon curve.
    char_widths = [max(4.0, scratch.textlength(ch, font=font)) for ch in text]
    total_w = sum(char_widths)
    span = max(max_width * 0.92, total_w)

    def _ribbon_curve(u: float) -> Tuple[float, float]:
        """u in [-1, 1] -> (dy_offset, slope_deg) matching official Hearthstone ribbons."""
        if curve_mode == "minion":
            dy = -9.5 * math.sin(u * 1.35) + 3.0 * (u * u)
            d_dy_du = -9.5 * 1.35 * math.cos(u * 1.35) + 6.0 * u
            angle = math.degrees(math.atan2(d_dy_du, span * 0.5))
            return dy, angle
        if curve_mode == "spell":
            dy = 15.0 * (u * u) - 6.0
            d_dy_du = 30.0 * u
            angle = math.degrees(math.atan2(d_dy_du, span * 0.5))
            return dy, angle
        if curve_mode == "hero":
            dy = 14.0 * (u * u) - 5.0
            d_dy_du = 28.0 * u
            angle = math.degrees(math.atan2(d_dy_du, span * 0.5))
            return dy, angle
        dy = -9.0 * (u * u) + 3.5
        d_dy_du = -18.0 * u
        angle = math.degrees(math.atan2(d_dy_du, span * 0.5))
        return dy, angle

    cursor = -total_w / 2.0
    tile_sz = int(font_size * 2.4)
    for ch, cw in zip(text, char_widths):
        x_rel = cursor + cw / 2.0
        u = max(-1.0, min(1.0, x_rel / (span / 2.0)))
        dy, angle_deg = _ribbon_curve(u)

        tile = Image.new("RGBA", (tile_sz, tile_sz), (0, 0, 0, 0))
        td = ImageDraw.Draw(tile)
        td.text(
            (tile_sz // 2, tile_sz // 2 + 2),
            ch,
            font=font,
            anchor="mm",
            fill="#000000",
            stroke_width=2,
            stroke_fill="#000000",
        )
        td.text(
            (tile_sz // 2, tile_sz // 2),
            ch,
            font=font,
            anchor="mm",
            fill="#ffffff",
            stroke_width=2,
            stroke_fill="#000000",
        )
        rot = tile.rotate(-angle_deg, resample=Image.Resampling.BICUBIC, expand=True)
        px = int(round(center_x + x_rel - rot.width / 2.0))
        py = int(round(base_y + dy - rot.height / 2.0))
        canvas.alpha_composite(rot, (px, py))
        cursor += cw


def _draw_hs_number(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    value: int,
    fp: str,
    size: int = 86,
):
    draw_hs_stat_number(
        draw,
        cx,
        cy,
        value,
        size=size,
        stroke_width=5,
        fill="#ffffff",
        stroke_fill="#000000",
        shadow_offset=(0, 3),
        fallback_path=fp,
    )


def _draw_description_box(
    draw: ImageDraw.ImageDraw,
    text: str,
    fp: str,
    *,
    cx: float,
    y0: float,
    y1: float,
    max_width: int,
    dark_bg: bool = False,
):
    body = text.strip() or "一张充满神秘力量的卡牌。"
    box_h = y1 - y0
    # Match official hs.blizzard.cn/cards/ scaling: punchier 29px for 1-2 lines, smoothly stepping down for longer text.
    chosen_font = load_body_font(23, fp)
    chosen_lines: List[List[Tuple[str, bool]]] = []
    chosen_step = 30
    for size in (29, 26, 23, 21, 19, 17):
        f = load_body_font(size, fp)
        step = int(size * 1.28)
        max_l = max(2, int(box_h // step))
        lines = _wrap_rich_lines(draw, body, f, max_width, max_lines=max_l + 1)
        if len(lines) <= max_l or size == 17:
            if size == 29 and len(lines) > 2:
                continue
            chosen_font = f
            chosen_lines = lines[:max_l]
            chosen_step = step
            break

    fg_normal = "#f5efe6" if dark_bg else "#1b140d"
    fg_bold = "#ffffff" if dark_bg else "#0d0804"
    block_h = (len(chosen_lines) - 1) * chosen_step + chosen_font.size if chosen_lines else 0
    ty = y0 + (box_h - block_h) / 2.0

    for parts in chosen_lines:
        line_w = sum(draw.textlength(seg, font=chosen_font) for seg, _ in parts)
        lx = cx - line_w / 2.0
        for seg, is_bold in parts:
            if is_bold:
                draw.text((lx, ty), seg, font=chosen_font, fill=fg_bold)
                draw.text((lx + 1.0, ty), seg, font=chosen_font, fill=fg_bold)
                draw.text((lx + 0.5, ty + 0.6), seg, font=chosen_font, fill=fg_bold)
            else:
                draw.text((lx, ty), seg, font=chosen_font, fill=fg_normal)
            lx += draw.textlength(seg, font=chosen_font)
        ty += chosen_step


def _compose_official_card(
    spec: DiyCardSpec, artwork_bytes: Optional[bytes], fp: str
) -> Image.Image:
    """Compose an official-fidelity Hearthstone card on a transparent 540x696 canvas."""
    ctype = _TYPE_SLUG.get(spec.card_type, "minion")
    cslug = _CLASS_SLUG.get(spec.card_class, "neutral")
    rslug = _RARITY_SLUG.get(spec.rarity)  # None for FREE

    card = Image.new("RGBA", (_CARD_W, _CARD_H), (0, 0, 0, 0))

    # 1. Portrait Artwork Layer clipped strictly inside the official card frame's interior hole.
    hole_mask, hole_bbox = _portrait_hole_mask(ctype, cslug)
    hx0, hy0, hx1, hy1 = hole_bbox
    hw, hh = max(1, hx1 - hx0), max(1, hy1 - hy0)
    art_layer = Image.new("RGBA", (_CARD_W, _CARD_H), (0, 0, 0, 0))
    if artwork_bytes:
        try:
            with Image.open(BytesIO(artwork_bytes)) as src:
                trimmed = _trim_letterbox(src)
                fitted = ImageOps.fit(
                    trimmed, (hw, hh), Image.Resampling.LANCZOS, centering=(0.5, 0.36)
                ).convert("RGBA")
                art_layer.paste(fitted, (hx0, hy0))
        except (OSError, Image.DecompressionBombError):
            art_layer.paste(Image.new("RGBA", (hw, hh), "#222b3d"), (hx0, hy0))
    else:
        art_layer.paste(Image.new("RGBA", (hw, hh), "#222b3d"), (hx0, hy0))

    clipped_art = Image.new("RGBA", (_CARD_W, _CARD_H), (0, 0, 0, 0))
    clipped_art.paste(art_layer, (0, 0), hole_mask)
    card = Image.alpha_composite(card, clipped_art)

    # 2. Official sculpted class frame on top of artwork (portrait peeks through frame cutout!).
    frame_img = _load_asset(f"frames/{ctype}/{cslug}.png") or _load_asset(f"frames/{ctype}/neutral.png")
    _paste_centered(card, frame_img, 0, -20)

    # 3. Description parchment / dark steel area + rarity socket + rarity gem + name ribbon.
    mana_crystal = load_mana_crystal((106, 109)) or _load_asset("materials/cost-crystal.png")

    if ctype == "minion":
        _paste_centered(card, _load_asset("materials/minion-desc.png"), 0, 407)
        if rslug:
            _paste_centered(card, _load_asset("materials/minion-rarity-mask.png"), 13, 370)
            _paste_centered(card, _load_asset(f"materials/rarity-{rslug}.png"), 6.5, 381)
        _paste_centered(card, _load_asset("materials/minion-name.png"), 0, 323)
        _paste_centered(card, mana_crystal, -160, 58)
        _paste_centered(card, _load_asset("materials/attack.png"), -170, 505)
        _paste_centered(card, _load_asset("materials/vitality.png"), 156, 511)
        if spec.race:
            _paste_centered(card, _load_asset("materials/minion-kind.png"), 7, 546)
        if rslug == "legendary":
            _paste_centered(card, _load_asset("materials/minion-dragon.png"), 50, 21)

        _draw_ribbon_title(
            card, spec.name, fp, center_x=_CX + 2, base_y=356 + _Y_SHIFT, max_width=292, curve_mode="minion"
        )
        draw = ImageDraw.Draw(card)
        _draw_hs_number(draw, _CX - 160, 111 + _Y_SHIFT, spec.cost, fp, size=94)
        _draw_hs_number(draw, _CX - 160, 578 + _Y_SHIFT, spec.attack if spec.attack is not None else 0, fp, size=86)
        _draw_hs_number(draw, _CX + 157, 578 + _Y_SHIFT, spec.health if spec.health is not None else 1, fp, size=86)
        _draw_description_box(
            draw,
            spec.text,
            fp,
            cx=_CX + 2,
            y0=428 + _Y_SHIFT,
            y1=(554 if spec.race else 578) + _Y_SHIFT,
            max_width=278,
            dark_bg=False,
        )
        if spec.race:
            rf = load_title_font(23, fp)
            draw.text(
                (_CX + 6, 586 + _Y_SHIFT),
                fit_text(draw, spec.race, rf, 170),
                font=rf,
                anchor="mm",
                fill="#ffffff",
                stroke_width=3,
                stroke_fill="#000000",
            )

    elif ctype == "spell":
        _paste_centered(card, _load_asset("materials/spell-desc.png"), 0, -20)
        if rslug:
            _paste_centered(card, _load_asset("materials/spell-rarity-mask.png"), 0, 379)
            _paste_centered(card, _load_asset(f"materials/rarity-{rslug}.png"), 0, 390)
        _paste_centered(card, _load_asset("materials/spell-name.png"), 0, 316)
        _paste_centered(card, mana_crystal, -160, 58)
        if spec.race:
            _paste_centered(card, _load_asset("materials/spell-kind.png"), 0, -21)
        if rslug == "legendary":
            _paste_centered(card, _load_asset("materials/spell-dragon.png"), 68, 49)

        _draw_ribbon_title(
            card, spec.name, fp, center_x=_CX, base_y=362 + _Y_SHIFT, max_width=296, curve_mode="spell"
        )
        draw = ImageDraw.Draw(card)
        _draw_hs_number(draw, _CX - 160, 111 + _Y_SHIFT, spec.cost, fp, size=94)
        _draw_description_box(
            draw,
            spec.text,
            fp,
            cx=_CX,
            y0=438 + _Y_SHIFT,
            y1=(554 if spec.race else 582) + _Y_SHIFT,
            max_width=268,
            dark_bg=False,
        )
        if spec.race:
            rf = load_title_font(23, fp)
            draw.text(
                (_CX, 578 + _Y_SHIFT),
                fit_text(draw, spec.race, rf, 170),
                font=rf,
                anchor="mm",
                fill="#ffffff",
                stroke_width=3,
                stroke_fill="#000000",
            )

    elif ctype == "weapon":
        _paste_centered(card, _load_asset("materials/weapon-desc.png"), 0, 407)
        if rslug:
            _paste_centered(card, _load_asset("materials/weapon-rarity-mask.png"), 1, 364)
            _paste_centered(card, _load_asset(f"materials/rarity-{rslug}.png"), 1, 384)
        _paste_centered(card, _load_asset("materials/weapon-name.png"), 0, 323)
        _paste_centered(card, mana_crystal, -160, 58)
        _paste_centered(card, _load_asset("materials/weapon-attack.png"), -160, 530)
        _paste_centered(card, _load_asset("materials/weapon-durability.png"), 158, 525)
        if spec.race:
            _paste_centered(card, _load_asset("materials/weapon-kind.png"), -1, 556)
        if rslug == "legendary":
            _paste_centered(card, _load_asset("materials/weapon-dragon.png"), 51, 32)

        _draw_ribbon_title(
            card, spec.name, fp, center_x=_CX, base_y=356 + _Y_SHIFT, max_width=292, curve_mode="flat"
        )
        draw = ImageDraw.Draw(card)
        _draw_hs_number(draw, _CX - 160, 111 + _Y_SHIFT, spec.cost, fp, size=94)
        _draw_hs_number(draw, _CX - 160, 579 + _Y_SHIFT, spec.attack if spec.attack is not None else 1, fp, size=86)
        _draw_hs_number(draw, _CX + 157, 578 + _Y_SHIFT, spec.health if spec.health is not None else 2, fp, size=86)
        _draw_description_box(
            draw,
            spec.text,
            fp,
            cx=_CX,
            y0=432 + _Y_SHIFT,
            y1=(554 if spec.race else 578) + _Y_SHIFT,
            max_width=272,
            dark_bg=True,
        )
        if spec.race:
            rf = load_title_font(22, fp)
            draw.text(
                (_CX, 574 + _Y_SHIFT),
                fit_text(draw, spec.race, rf, 160),
                font=rf,
                anchor="mm",
                fill="#ffffff",
                stroke_width=3,
                stroke_fill="#000000",
            )

    elif ctype == "hero":
        _paste_centered(card, _load_asset("materials/hero-desc.png"), 0, 382)
        if rslug:
            _paste_centered(card, _load_asset("materials/hero-rarity-mask.png"), 0, 369)
            _paste_centered(card, _load_asset(f"materials/rarity-{rslug}.png"), -2, 381)
        _paste_centered(card, _load_asset("materials/hero-name.png"), 0, 316)
        _paste_centered(card, mana_crystal, -160, 58)
        _paste_centered(card, _load_asset("materials/armor.png"), 156, 528)
        if rslug == "legendary":
            _paste_centered(card, _load_asset("materials/hero-dragon.png"), 45, 12)

        _draw_ribbon_title(
            card, spec.name, fp, center_x=_CX, base_y=362 + _Y_SHIFT, max_width=292, curve_mode="hero"
        )
        draw = ImageDraw.Draw(card)
        _draw_hs_number(draw, _CX - 160, 111 + _Y_SHIFT, spec.cost, fp, size=94)
        _draw_hs_number(draw, _CX + 156, 579 + _Y_SHIFT, spec.health if spec.health is not None else 5, fp, size=86)
        _draw_description_box(
            draw,
            spec.text,
            fp,
            cx=_CX,
            y0=428 + _Y_SHIFT,
            y1=578 + _Y_SHIFT,
            max_width=276,
            dark_bg=False,
        )

    else:  # location
        _paste_centered(card, _load_asset("materials/location-desc.png"), 0, 395)
        if rslug:
            _paste_centered(card, _load_asset("materials/location-rarity-mask.png"), 0, 391)
            _paste_centered(card, _load_asset(f"materials/rarity-{rslug}.png"), -1, 393)
        _paste_centered(card, _load_asset("materials/location-name.png"), 7, 325)
        _paste_centered(card, mana_crystal, -160, 67)
        _paste_centered(card, _load_asset("materials/weapon-durability.png"), 163, 525)
        if rslug == "legendary":
            _paste_centered(card, _load_asset("materials/location-dragon.png"), 65, -5)

        _draw_ribbon_title(
            card, spec.name, fp, center_x=_CX + 4, base_y=366 + _Y_SHIFT, max_width=296, curve_mode="location"
        )
        draw = ImageDraw.Draw(card)
        _draw_hs_number(draw, _CX - 160, 120 + _Y_SHIFT, spec.cost, fp, size=94)
        _draw_hs_number(draw, _CX + 162, 578 + _Y_SHIFT, spec.health if spec.health is not None else 3, fp, size=86)
        _draw_description_box(
            draw,
            spec.text,
            fp,
            cx=_CX + 2,
            y0=444 + _Y_SHIFT,
            y1=580 + _Y_SHIFT,
            max_width=270,
            dark_bg=False,
        )

    # Trim transparent excess around the finished card cleanly while keeping crisp margin.
    bbox = card.getbbox()
    if bbox:
        return card.crop(bbox)
    return card


def render_diy_card(
    spec: DiyCardSpec,
    artwork_bytes: Optional[bytes],
    *,
    review: Optional[DiyCardReview] = None,
    header_badge: str = "",
    show_flavor: bool = True,
    font_file: str = "",
) -> bytes:
    """Render an official-style Hearthstone card PNG with optional flavor & balance review panel."""
    fp = font_path(font_file)
    badge_font = ImageFont.truetype(fp, 18)
    flavor_font = ImageFont.truetype(fp, 17)
    rev_title_font = ImageFont.truetype(fp, 22)
    rev_body_font = ImageFont.truetype(fp, 19)

    card_sprite = _compose_official_card(spec, artwork_bytes, fp)
    cw, ch = card_sprite.size

    width = max(580, cw + 96)
    pad_x = 30
    top_pad = 58 if header_badge else 24

    clean_flavor = _clean_flavor(spec.flavor) if (show_flavor and spec.flavor) else ""
    scratch = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    fl_lines = (
        _wrap_plain(scratch, f"「{clean_flavor}」", flavor_font, width - pad_x * 2 - 36, max_lines=2)
        if clean_flavor
        else []
    )
    flavor_h = (22 + len(fl_lines) * 24 + 8) if fl_lines else 0

    rev_lines = (
        _wrap_plain(scratch, review.comment, rev_body_font, width - pad_x * 2 - 44, max_lines=6)
        if review is not None
        else []
    )
    review_h = (66 + len(rev_lines) * 28 + 20) if review is not None else 0

    card_top = top_pad + 6
    card_bottom = card_top + ch
    height = card_bottom + 20 + flavor_h + review_h + 14

    canvas = Image.new("RGBA", (width, height), "#0d121c")
    draw = ImageDraw.Draw(canvas)

    # Subtle tavern radial vignette glow behind the card (matching official card browser feel)
    glow_bg = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow_bg)
    gx, gy = width // 2, card_top + ch // 2
    gdraw.ellipse((gx - 230, gy - 260, gx + 230, gy + 260), fill=(54, 72, 108, 72))
    glow_bg = glow_bg.filter(ImageFilter.GaussianBlur(radius=64))
    canvas = Image.alpha_composite(canvas, glow_bg)
    draw = ImageDraw.Draw(canvas)

    if header_badge:
        draw.rounded_rectangle(
            (pad_x, 14, width - pad_x, 48),
            radius=10,
            fill="#151d2c",
            outline="#bc8956",
            width=1,
        )
        draw.text(
            (width // 2, 31),
            header_badge,
            font=badge_font,
            anchor="mm",
            fill="#ffc178",
        )

    # Soft drop shadow under the authentic card silhouette
    card_x = (width - cw) // 2
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    shadow_shape = Image.new("RGBA", (cw, ch), (0, 0, 0, 185))
    shadow.paste(shadow_shape, (card_x, card_top + 10), card_sprite.getchannel("A"))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=14))
    canvas = Image.alpha_composite(canvas, shadow)
    canvas.alpha_composite(card_sprite, (card_x, card_top))
    draw = ImageDraw.Draw(canvas)

    cur_y = card_bottom + 16

    if fl_lines:
        box_h = flavor_h - 8
        draw.rounded_rectangle(
            (pad_x, cur_y, width - pad_x, cur_y + box_h),
            radius=12,
            fill="#151c29",
            outline="#3a4254",
            width=1,
        )
        fy = cur_y + (box_h - len(fl_lines) * 24) // 2 + 12
        for fl in fl_lines:
            draw.text((width // 2, fy), fl, font=flavor_font, anchor="mm", fill="#c9ba9e")
            fy += 24
        cur_y += flavor_h

    if review is not None:
        ry0 = cur_y + 4
        ry1 = ry0 + review_h - 8
        score = min(max(review.score, 1), 5)
        score_color = (
            "#ff7a7a" if score <= 2 else "#ffd369" if score == 3 else "#7be0b0"
        )
        draw.rounded_rectangle(
            (pad_x, ry0, width - pad_x, ry1),
            radius=14,
            fill="#161b29",
            outline="#bc8956",
            width=2,
        )
        draw.line((pad_x + 20, ry0 + 1, pad_x + 240, ry0 + 1), fill=score_color, width=2)
        stars = "★" * score + "☆" * (5 - score)
        draw.text(
            (pad_x + 22, ry0 + 18),
            f"营地平衡锐评  {stars}  {score}/5 分",
            font=rev_title_font,
            fill=score_color,
        )
        tag = review.verdict_tag or f"{score} 分卡"
        tw = int(draw.textlength(tag, font=badge_font)) + 20
        tx0 = width - pad_x - 20 - tw
        draw.rounded_rectangle(
            (tx0, ry0 + 16, width - pad_x - 20, ry0 + 44),
            radius=8,
            fill="#282019",
            outline=score_color,
            width=1,
        )
        draw.text((tx0 + tw // 2, ry0 + 30), tag, font=badge_font, anchor="mm", fill=score_color)

        ly = ry0 + 58
        for rl in rev_lines:
            draw.text((pad_x + 22, ly), rl, font=rev_body_font, fill="#e9e2d6")
            ly += 28

    buf = BytesIO()
    canvas.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()
