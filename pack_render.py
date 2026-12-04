from io import BytesIO
from typing import Dict, Optional, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from .pack_sim import PackBatchResult, PackResult, PulledCard
from .render import fit_text, font_path

RARITY_GLOW = {
    "COMMON": None,
    "RARE": (70, 165, 255, 225),
    "EPIC": (195, 92, 255, 235),
    "LEGENDARY": (255, 166, 48, 245),
}
GOLD_GLOW = (255, 214, 92, 245)
SIG_GLOW = (118, 235, 255, 245)


def _load_card_png(
    raw: Optional[bytes], size: Tuple[int, int], card: PulledCard, font_file: str
) -> Image.Image:
    w, h = size
    if raw:
        try:
            with Image.open(BytesIO(raw)) as src:
                rgba = src.convert("RGBA")
                return ImageOps.contain(rgba, (w, h), Image.Resampling.LANCZOS)
        except (OSError, Image.DecompressionBombError):
            pass

    # Clean fallback card plaque if an official render is unavailable.
    card_img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(card_img)
    border = {
        "LEGENDARY": "#ffb649",
        "EPIC": "#cb77ff",
        "RARE": "#5cb2ff",
    }.get(card.rarity, "#8f99ad")
    draw.rounded_rectangle(
        (8, 12, w - 8, h - 12), radius=16, fill="#1b2332", outline=border, width=3
    )
    try:
        fp = font_path(font_file)
        f_title = ImageFont.truetype(fp, max(16, w // 11))
        draw.text(
            (w // 2, h // 2),
            fit_text(draw, card.card.name, f_title, w - 34),
            font=f_title,
            anchor="mm",
            fill="#f7f0e6",
        )
    except Exception:
        pass
    return card_img


def _decorate_card(
    pulled: PulledCard,
    raw_png: Optional[bytes],
    card_size: Tuple[int, int],
    font_file: str,
    badge_font: ImageFont.FreeTypeFont,
) -> Image.Image:
    cw, ch = card_size
    pad = 22
    canvas = Image.new("RGBA", (cw + pad * 2, ch + pad * 2), (0, 0, 0, 0))
    card_img = _load_card_png(raw_png, (cw, ch), pulled, font_file)
    ox = pad + (cw - card_img.width) // 2
    oy = pad + (ch - card_img.height) // 2

    # Build glow from card alpha silhouette so outer edges radiate naturally.
    glow_color = (
        SIG_GLOW
        if pulled.is_signature
        else GOLD_GLOW
        if (pulled.is_golden and pulled.rarity == "LEGENDARY")
        else RARITY_GLOW.get(pulled.rarity)
    )
    alpha = card_img.getchannel("A")

    if glow_color is not None:
        glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        color_fill = Image.new("RGBA", card_img.size, glow_color)
        glow.paste(color_fill, (ox, oy), alpha)
        glow = glow.filter(ImageFilter.GaussianBlur(radius=12 if pulled.rarity == "LEGENDARY" else 8))
        canvas = Image.alpha_composite(canvas, glow)
        canvas = Image.alpha_composite(canvas, glow)

    if pulled.is_golden and glow_color != GOLD_GLOW:
        gglow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        gglow.paste(Image.new("RGBA", card_img.size, GOLD_GLOW), (ox, oy), alpha)
        gglow = gglow.filter(ImageFilter.GaussianBlur(radius=7))
        canvas = Image.alpha_composite(canvas, gglow)

    # Apply subtle golden sheen overlay directly onto golden/signature cards.
    if pulled.is_golden or pulled.is_signature:
        sheen = Image.new("RGBA", card_img.size, (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(sheen)
        sw, sh = card_img.size
        tint = (140, 240, 255, 42) if pulled.is_signature else (255, 215, 90, 46)
        sdraw.polygon(
            [(int(sw * 0.12), 0), (int(sw * 0.44), 0), (int(sw * 0.85), sh), (int(sw * 0.55), sh)],
            fill=tint,
        )
        sdraw.polygon(
            [(int(sw * 0.58), 0), (int(sw * 0.70), 0), (sw, int(sh * 0.65)), (int(sw * 0.88), int(sh * 0.65))],
            fill=(255, 245, 200, 38),
        )
        masked_sheen = Image.new("RGBA", card_img.size, (0, 0, 0, 0))
        masked_sheen.paste(sheen, (0, 0), alpha)
        card_img = Image.alpha_composite(card_img, masked_sheen)

    canvas.paste(card_img, (ox, oy), card_img)

    # Crisp corner tag for Golden / Signature cards.
    if pulled.is_signature or pulled.is_golden:
        tag_text = "异画" if pulled.is_signature else "金色"
        bg = (22, 68, 92, 235) if pulled.is_signature else (92, 62, 16, 235)
        fg = "#aef4ff" if pulled.is_signature else "#ffe27a"
        outline = "#76ebff" if pulled.is_signature else "#ffd258"
        d = ImageDraw.Draw(canvas)
        tw = int(d.textlength(tag_text, font=badge_font)) + 16
        th = 24
        bx = ox + card_img.width - tw - 8
        by = oy + 26
        d.rounded_rectangle((bx, by, bx + tw, by + th), radius=8, fill=bg, outline=outline, width=1)
        d.text((bx + tw // 2, by + th // 2), tag_text, font=badge_font, anchor="mm", fill=fg)

    return canvas


def render_single_pack(
    player_name: str,
    batch: PackBatchResult,
    card_images: Dict[str, bytes],
    font_file: str = "",
) -> bytes:
    fp = font_path(font_file)
    title_font = ImageFont.truetype(fp, 32)
    sub_font = ImageFont.truetype(fp, 19)
    badge_font = ImageFont.truetype(fp, 15)
    verdict_font = ImageFont.truetype(fp, 21)

    pack: PackResult = batch.packs[0]
    width, height = 1420, 620
    bg = Image.new("RGBA", (width, height), "#0d121c")
    draw = ImageDraw.Draw(bg)

    # Header bar
    draw.rounded_rectangle(
        (26, 18, width - 26, 112),
        radius=16,
        fill="#151e2d",
        outline="#5a4934",
        width=2,
    )
    accent = "#ffd65c" if batch.is_golden_pack else "#bc8956"
    draw.line((48, 19, 340, 19), fill=accent, width=2)
    pack_label = f"《{batch.set_name}》{'金包' if batch.is_golden_pack else '卡包'}"
    draw.text(
        (48, 30),
        fit_text(draw, f"{player_name} 开启了 {pack_label}", title_font, width - 340),
        font=title_font,
        fill="#f7f0e6",
    )
    draw.text(
        (width - 48, 42),
        f"本包价值 {pack.dust} 尘",
        font=verdict_font,
        anchor="ra",
        fill="#ffda64",
    )
    draw.text(
        (48, 76),
        fit_text(draw, batch.pity_hint, sub_font, width - 96),
        font=sub_font,
        fill="#a8b8d0",
    )

    # 5 cards arranged in subtle fan arc
    card_size = (232, 336)
    angles = (5.0, 2.5, 0.0, -2.5, -5.0)
    y_offsets = (22, 6, 0, 6, 22)
    slot_step = 266
    start_x = (width - (slot_step * 4 + card_size[0])) // 2

    for idx, pulled in enumerate(pack.cards):
        tile = _decorate_card(
            pulled, card_images.get(pulled.card.id), card_size, font_file, badge_font
        )
        rotated = tile.rotate(angles[idx], resample=Image.Resampling.BICUBIC, expand=True)
        cx = start_x + idx * slot_step + card_size[0] // 2
        cy = 136 + card_size[1] // 2 + y_offsets[idx]
        bg.alpha_composite(rotated, (cx - rotated.width // 2, cy - rotated.height // 2))

    # Footer verdict card
    draw.rounded_rectangle(
        (26, height - 92, width - 26, height - 20),
        radius=14,
        fill="#151d2a",
        outline="#464d5e",
        width=1,
    )
    draw.text(
        (48, height - 56),
        fit_text(draw, f"欧非鉴定：{batch.verdict}", verdict_font, width - 96),
        font=verdict_font,
        anchor="lm",
        fill="#ffe0a3",
    )

    out = BytesIO()
    bg.convert("RGB").save(out, format="PNG")
    return out.getvalue()


def render_five_packs(
    player_name: str,
    batch: PackBatchResult,
    card_images: Dict[str, bytes],
    font_file: str = "",
) -> bytes:
    fp = font_path(font_file)
    title_font = ImageFont.truetype(fp, 32)
    sub_font = ImageFont.truetype(fp, 19)
    row_font = ImageFont.truetype(fp, 20)
    badge_font = ImageFont.truetype(fp, 13)

    card_size = (176, 256)
    row_h = 278
    header_h = 148
    footer_h = 68
    width = 1140
    height = header_h + len(batch.packs) * row_h + footer_h + 24

    bg = Image.new("RGBA", (width, height), "#0d121c")
    draw = ImageDraw.Draw(bg)

    draw.rounded_rectangle(
        (24, 18, width - 24, header_h - 10),
        radius=16,
        fill="#151e2d",
        outline="#5a4934",
        width=2,
    )
    accent = "#ffd65c" if batch.is_golden_pack else "#bc8956"
    draw.line((44, 19, 340, 19), fill=accent, width=2)
    pack_label = f"《{batch.set_name}》{'金包' if batch.is_golden_pack else '卡包'} 五连抽"
    draw.text(
        (44, 30),
        fit_text(draw, f"{player_name} · {pack_label}", title_font, width - 300),
        font=title_font,
        fill="#f7f0e6",
    )
    draw.text(
        (width - 44, 42),
        f"总计 {batch.total_dust} 尘",
        font=title_font,
        anchor="ra",
        fill="#ffda64",
    )
    summary = (
        f"出货：橙卡 {batch.legendaries}（金橙 {batch.golden_legendaries} · 异画 {batch.signatures}）"
        f" · 紫卡 {batch.epics} · {batch.pity_hint}"
    )
    draw.text(
        (44, 78),
        fit_text(draw, summary, sub_font, width - 88),
        font=sub_font,
        fill="#b8c6db",
    )
    draw.text(
        (44, 108),
        fit_text(draw, f"欧非鉴定：{batch.verdict}", sub_font, width - 88),
        font=sub_font,
        fill="#ffe0a3",
    )

    y = header_h + 4
    for p_idx, pack in enumerate(batch.packs, start=1):
        draw.rounded_rectangle(
            (24, y, width - 24, y + row_h - 12),
            radius=14,
            fill="#141a26",
            outline="#323b4d" if not pack.hit_legendary else "#d99b43",
            width=2 if pack.hit_legendary else 1,
        )
        draw.text((46, y + 96), f"#{p_idx}", font=title_font, fill="#ffc178" if pack.hit_legendary else "#8d9ab2")
        draw.text((44, y + 142), f"{pack.dust} 尘", font=row_font, fill="#ffda64")
        if pack.hit_pity_legendary:
            draw.text((44, y + 174), "触发保底", font=badge_font, fill="#84c3ff")

        x0 = 148
        step = 188
        for c_idx, pulled in enumerate(pack.cards):
            tile = _decorate_card(
                pulled, card_images.get(pulled.card.id), card_size, font_file, badge_font
            )
            tx = x0 + c_idx * step - 22
            ty = y + (row_h - 12 - tile.height) // 2
            bg.alpha_composite(tile, (tx, ty))
        y += row_h

    draw.text(
        (28, height - 42),
        "发送 /欧非鉴定 查看个人历史总开包统计与各扩展包保底进度",
        font=sub_font,
        fill="#8d9ab2",
    )
    out = BytesIO()
    bg.convert("RGB").save(out, format="PNG")
    return out.getvalue()
