import math
from functools import lru_cache
from io import BytesIO
from typing import Dict, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .hs_fonts import trim_artwork_letterbox
from .render import fit_text, font_path, open_art, trim_tile_padding
from .yogg_sim import YoggDuelReport, YoggSoloReport

TONE_STYLES = {
    "good": ("#7be0b0", "#173028", "#3d8c68"),
    "bad": ("#ff8f8f", "#34191e", "#a8444f"),
    "chaos": ("#dfa0ff", "#2a1938", "#8f52c7"),
    "neutral": ("#9fb8d9", "#1a2230", "#495873"),
}

_ROW_BG_RGB = (21, 25, 38)  # #151926


@lru_cache(maxsize=8)
def _yogg_row_veil(art_w: int) -> Image.Image:
    """Horizontal dark gradient veil: seamless fade-in on left, readable art middle, dark right edge."""
    w = max(8, art_w)
    veil = Image.new("RGBA", (w, 1))
    r, g, b = _ROW_BG_RGB
    pixels = []
    denom = max(1, w - 1)
    for x in range(w):
        t = x / denom
        if t < 0.30:
            # Smooth cosine ease from opaque row bg (255) to translucent window (126).
            k = 0.5 * (1.0 - math.cos(math.pi * (t / 0.30)))
            alpha = int(round(255 - (255 - 126) * k))
        elif t <= 0.76:
            # Gentle darkening across middle so art stays vivid without overpowering long summaries.
            k = (t - 0.30) / 0.46
            alpha = int(round(126 + 16 * k))
        else:
            # Deepen under right-side status pill & HP snapshot for crisp contrast.
            k = 0.5 * (1.0 - math.cos(math.pi * ((t - 0.76) / 0.24)))
            alpha = int(round(142 + (212 - 142) * k))
        pixels.append((r, g, b, max(0, min(255, alpha))))
    veil.putdata(pixels)
    return veil


@lru_cache(maxsize=8)
def _rounded_mask(w: int, h: int, radius: int) -> Image.Image:
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    return mask


def _draw_spell_row_bg(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    *,
    border_color: str,
    raw_art: Optional[bytes],
    radius: int = 10,
):
    """Draw a spell timeline row with optional right-anchored gradient-faded spell artwork."""
    art = open_art(raw_art) if raw_art else None
    if art is None:
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle(
            (x, y, x + w, y + h),
            radius=radius,
            fill="#151926",
            outline=border_color,
            width=1,
        )
        return

    row = Image.new("RGBA", (w, h), _ROW_BG_RGB + (255,))
    art_w = min(w - 140, max(360, int(w * 0.62)))
    cleaned = trim_tile_padding(art)
    fitted = ImageOps.fit(
        cleaned, (art_w, h), Image.Resampling.LANCZOS, centering=(0.5, 0.42)
    ).convert("RGBA")
    veil = _yogg_row_veil(art_w).resize((art_w, h), Image.Resampling.BILINEAR)
    blended = Image.alpha_composite(fitted, veil)
    row.paste(blended, (w - art_w, 0), blended)

    mask = _rounded_mask(w, h, radius)
    canvas.paste(row.convert("RGB"), (x, y), mask)
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(
        (x, y, x + w, y + h),
        radius=radius,
        outline=border_color,
        width=1,
    )


def _paste_round_avatar(
    canvas: Image.Image,
    raw: Optional[bytes],
    box: Tuple[int, int, int],
    fallback_text: str,
    accent: str,
    font: ImageFont.FreeTypeFont,
):
    x, y, size = box
    draw = ImageDraw.Draw(canvas)
    avatar = None
    if raw:
        try:
            with Image.open(BytesIO(raw)) as src:
                trimmed = trim_artwork_letterbox(src)
                avatar = ImageOps.fit(
                    trimmed, (size, size), Image.Resampling.LANCZOS, centering=(0.5, 0.36)
                )
        except (OSError, Image.DecompressionBombError):
            avatar = None

    if avatar is not None:
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            (0, 0, size - 1, size - 1), radius=14, fill=255
        )
        canvas.paste(avatar, (x, y), mask)
    else:
        draw.rounded_rectangle((x, y, x + size, y + size), radius=14, fill="#242c3e")
        ch = (fallback_text.strip() or "?")[0]
        draw.text(
            (x + size // 2, y + size // 2), ch, font=font, anchor="mm", fill="#f7f0e6"
        )
    draw.rounded_rectangle(
        (x, y, x + size - 1, y + size - 1), radius=14, outline=accent, width=2
    )


def _draw_hp_bar(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    hp: int,
    armor: int,
    label: str,
    font: ImageFont.FreeTypeFont,
):
    draw.rounded_rectangle((x, y, x + w, y + h), radius=8, fill="#1a1f2c", outline="#444c5e", width=1)
    ratio = min(max(hp, 0), 30) / 30.0
    fill_w = max(0, int((w - 4) * ratio))
    bar_color = "#d64545" if hp > 10 else "#ff4d4d"
    if fill_w > 0:
        draw.rounded_rectangle((x + 2, y + 2, x + 2 + fill_w, y + h - 2), radius=6, fill=bar_color)
    hp_str = f"{label}  HP {hp}" + (f" (+{armor}甲)" if armor > 0 else "")
    draw.text((x + 12, y + h // 2), hp_str, font=font, anchor="lm", fill="#ffffff")


def render_yogg_solo_report(
    report: YoggSoloReport,
    yogg_art: Optional[bytes] = None,
    font_file: str = "",
    spell_tiles: Optional[Dict[str, bytes]] = None,
) -> bytes:
    fp = font_path(font_file)
    title_font = ImageFont.truetype(fp, 32)
    sub_font = ImageFont.truetype(fp, 18)
    row_title_font = ImageFont.truetype(fp, 19)
    row_body_font = ImageFont.truetype(fp, 17)
    badge_font = ImageFont.truetype(fp, 15)

    width = 860
    pad = 26
    row_w = width - pad * 2
    header_h = 192
    row_h = 64
    footer_h = 128
    height = header_h + len(report.logs) * (row_h + 8) + footer_h + 24

    image = Image.new("RGB", (width, height), "#0d101b")
    draw = ImageDraw.Draw(image)

    # Header card
    draw.rounded_rectangle(
        (pad, 20, width - pad, header_h - 10),
        radius=16,
        fill="#16192a",
        outline="#5b437a",
        width=2,
    )
    draw.line((pad + 20, 21, 340, 21), fill="#b983ff", width=2)
    _paste_round_avatar(image, yogg_art, (pad + 18, 38, 96), "尤", "#b983ff", title_font)

    tx = pad + 132
    draw.text(
        (tx, 34),
        fit_text(draw, f"尤格萨隆电影院 · {report.player_name}", title_font, width - tx - pad - 18),
        font=title_font,
        fill="#f7f0e6",
    )
    meta = (
        f"施放 {report.actual_spells}/{report.requested_spells} 法术 · "
        f"对敌 {report.damage_to_enemy} 伤 · 误伤自己 {report.damage_to_self} 伤 · 剩余手牌 {report.hand_count}"
    )
    draw.text(
        (tx, 78),
        fit_text(draw, meta, sub_font, width - tx - pad - 18),
        font=sub_font,
        fill="#c3b4db",
    )
    bar_w = (width - tx - pad - 34) // 2
    _draw_hp_bar(draw, tx, 114, bar_w, 34, report.self_hp, report.self_armor, "导演", sub_font)
    _draw_hp_bar(draw, tx + bar_w + 16, 114, bar_w, 34, report.enemy_hp, report.enemy_armor, "对手", sub_font)

    # Cast timeline rows with gradient spell artwork backgrounds
    tiles = spell_tiles or {}
    y = header_h + 4
    for log in report.logs:
        fg, bg, border = TONE_STYLES.get(log.tone, TONE_STYLES["neutral"])
        _draw_spell_row_bg(
            image,
            pad,
            y,
            row_w,
            row_h,
            border_color=border,
            raw_art=tiles.get(log.spell_id) if log.spell_id else None,
            radius=10,
        )
        draw = ImageDraw.Draw(image)
        # Tag pill on right
        tw = int(draw.textlength(log.tag, font=badge_font)) + 18
        tx_pill = width - pad - 14 - tw
        draw.rounded_rectangle(
            (tx_pill, y + 10, width - pad - 14, y + 34),
            radius=7,
            fill=bg,
            outline=border,
            width=1,
        )
        draw.text(
            (tx_pill + tw // 2, y + 22), log.tag, font=badge_font, anchor="mm", fill=fg
        )
        head = f"{log.actor}  [{log.spell_cost}费] 《{log.spell_name}》"
        draw.text(
            (pad + 16, y + 10),
            fit_text(draw, head, row_title_font, tx_pill - pad - 28),
            font=row_title_font,
            fill="#f7f2ea",
            stroke_width=1,
            stroke_fill="#0d101b",
        )
        draw.text(
            (pad + 16, y + 38),
            fit_text(draw, log.summary, row_body_font, width - pad * 2 - 140),
            font=row_body_font,
            fill="#d2dcf0",
            stroke_width=1,
            stroke_fill="#0d101b",
        )
        draw.text(
            (width - pad - 16, y + 40),
            log.hp_snapshot,
            font=badge_font,
            anchor="ra",
            fill="#c3cee3",
            stroke_width=1,
            stroke_fill="#0d101b",
        )
        y += row_h + 8

    # Footer verdict card
    draw.rounded_rectangle(
        (pad, y + 6, width - pad, height - 20),
        radius=14,
        fill="#1a1729",
        outline="#8f52c7" if report.ended_early else "#bc8956",
        width=2,
    )
    draw.text(
        (pad + 18, y + 22),
        fit_text(draw, f"谢幕状态：{report.end_reason}", row_title_font, width - pad * 2 - 36),
        font=row_title_font,
        fill="#ffc178" if report.ended_early else "#7be0b0",
    )
    draw.text(
        (pad + 18, y + 58),
        fit_text(draw, f"古神总评：{report.verdict}", sub_font, width - pad * 2 - 36),
        font=sub_font,
        fill="#f0e6ff",
    )

    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def render_yogg_duel_report(
    report: YoggDuelReport,
    p1_avatar: Optional[bytes] = None,
    p2_avatar: Optional[bytes] = None,
    font_file: str = "",
    spell_tiles: Optional[Dict[str, bytes]] = None,
) -> bytes:
    fp = font_path(font_file)
    title_font = ImageFont.truetype(fp, 30)
    sub_font = ImageFont.truetype(fp, 18)
    row_title_font = ImageFont.truetype(fp, 19)
    row_body_font = ImageFont.truetype(fp, 17)
    badge_font = ImageFont.truetype(fp, 15)

    width = 880
    pad = 26
    row_w = width - pad * 2
    header_h = 204
    row_h = 62
    footer_h = 132
    height = header_h + len(report.logs) * (row_h + 8) + footer_h + 24

    image = Image.new("RGB", (width, height), "#0d101b")
    draw = ImageDraw.Draw(image)

    # Versus header card
    draw.rounded_rectangle(
        (pad, 20, width - pad, header_h - 10),
        radius=16,
        fill="#16192a",
        outline="#5b437a",
        width=2,
    )
    draw.line((pad + 20, 21, width - pad - 20, 21), fill="#bc8956", width=2)

    draw.text(
        (width // 2, 42),
        "尤格萨隆 PVP 决斗战报",
        font=title_font,
        anchor="mm",
        fill="#ffc178",
    )
    _paste_round_avatar(image, p1_avatar, (pad + 18, 72, 86), report.p1_name, "#5eb3ff", title_font)
    _paste_round_avatar(image, p2_avatar, (width - pad - 104, 72, 86), report.p2_name, "#ff7b89", title_font)

    p1_tag = f"{report.p1_name}{' [胜]' if report.winner == 'p1' else ''}"
    p2_tag = f"{'[胜] ' if report.winner == 'p2' else ''}{report.p2_name}"
    draw.text((pad + 118, 76), fit_text(draw, p1_tag, row_title_font, 260), font=row_title_font, fill="#84c3ff")
    draw.text((width - pad - 118, 76), fit_text(draw, p2_tag, row_title_font, 260), font=row_title_font, anchor="ra", fill="#ff94a0")
    draw.text((width // 2, 114), "VS", font=title_font, anchor="mm", fill="#e8b981")

    _draw_hp_bar(draw, pad + 118, 114, 248, 34, report.p1_hp, report.p1_armor, "P1", sub_font)
    _draw_hp_bar(draw, width - pad - 366, 114, 248, 34, report.p2_hp, report.p2_armor, "P2", sub_font)
    draw.text(
        (width // 2, 170),
        f"共激战 {report.rounds} 回合 · 累计施放 {report.total_spells} 个真实法术",
        font=sub_font,
        anchor="mm",
        fill="#a7b3cc",
    )

    # Battle timeline with gradient spell artwork backgrounds
    tiles = spell_tiles or {}
    y = header_h + 4
    for log in report.logs:
        is_p1 = log.actor == "P1"
        side_color = "#5eb3ff" if is_p1 else "#ff7b89"
        actor_name = report.p1_name if is_p1 else report.p2_name
        fg, bg, border = TONE_STYLES.get(log.tone, TONE_STYLES["neutral"])
        _draw_spell_row_bg(
            image,
            pad,
            y,
            row_w,
            row_h,
            border_color="#30384c",
            raw_art=tiles.get(log.spell_id) if log.spell_id else None,
            radius=10,
        )
        draw = ImageDraw.Draw(image)
        draw.rectangle((pad + 1, y + 6, pad + 6, y + row_h - 6), fill=side_color)

        tw = int(draw.textlength(log.tag, font=badge_font)) + 18
        tx_pill = width - pad - 14 - tw
        draw.rounded_rectangle(
            (tx_pill, y + 9, width - pad - 14, y + 33),
            radius=7,
            fill=bg,
            outline=border,
            width=1,
        )
        draw.text((tx_pill + tw // 2, y + 21), log.tag, font=badge_font, anchor="mm", fill=fg)

        head = f"#{log.step_no}  {actor_name} 施放 [{log.spell_cost}费]《{log.spell_name}》"
        draw.text(
            (pad + 18, y + 9),
            fit_text(draw, head, row_title_font, tx_pill - pad - 30),
            font=row_title_font,
            fill="#f7f2ea",
            stroke_width=1,
            stroke_fill="#0d101b",
        )
        draw.text(
            (pad + 18, y + 36),
            fit_text(draw, log.summary, row_body_font, width - pad * 2 - 40),
            font=row_body_font,
            fill="#d2dcf0",
            stroke_width=1,
            stroke_fill="#0d101b",
        )
        y += row_h + 8

    # Footer MVP + verdict
    draw.rounded_rectangle(
        (pad, y + 6, width - pad, height - 20),
        radius=14,
        fill="#1a1729",
        outline="#bc8956",
        width=2,
    )
    draw.text(
        (pad + 18, y + 22),
        fit_text(draw, f"全场名场面：{report.mvp_line}", sub_font, width - pad * 2 - 36),
        font=sub_font,
        fill="#dfa0ff",
    )
    draw.text(
        (pad + 18, y + 58),
        fit_text(draw, f"决斗总评：{report.verdict}", row_title_font, width - pad * 2 - 36),
        font=row_title_font,
        fill="#ffe0a3",
    )

    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()
