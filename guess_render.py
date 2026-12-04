from io import BytesIO
from typing import Sequence, Tuple

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from .guess_card import VISUAL_MODE_NAMES
from .render import FontUnavailable, fit_text, font_path

ART_SIZE = 512
CROP_RATIOS = (0.30, 0.52, 0.76)
MOSAIC_GRIDS = (16, 28, 48)


def _open_artwork(raw: bytes) -> Image.Image:
    with Image.open(BytesIO(raw)) as source:
        if source.width > 2048 or source.height > 2048:
            raise ValueError("artwork dimensions too large")
        return ImageOps.fit(
            source.convert("RGB"),
            (ART_SIZE, ART_SIZE),
            Image.Resampling.LANCZOS,
        )


def _distort_crop(
    image: Image.Image, stage: int, focus: Tuple[float, float]
) -> Image.Image:
    ratio = CROP_RATIOS[min(max(stage, 0), len(CROP_RATIOS) - 1)]
    side = max(64, round(ART_SIZE * ratio))
    cx = round(ART_SIZE * min(max(focus[0], 0.25), 0.75))
    cy = round(ART_SIZE * min(max(focus[1], 0.25), 0.75))
    left = min(max(cx - side // 2, 0), ART_SIZE - side)
    top = min(max(cy - side // 2, 0), ART_SIZE - side)
    cropped = image.crop((left, top, left + side, top + side))
    return cropped.resize((ART_SIZE, ART_SIZE), Image.Resampling.LANCZOS)


def _distort_mosaic(image: Image.Image, stage: int) -> Image.Image:
    grid = MOSAIC_GRIDS[min(max(stage, 0), len(MOSAIC_GRIDS) - 1)]
    tiny = image.resize((grid, grid), Image.Resampling.BILINEAR)
    return tiny.resize((ART_SIZE, ART_SIZE), Image.Resampling.NEAREST)


def _distort_silhouette(image: Image.Image, stage: int) -> Image.Image:
    if stage >= 2:
        # Stage 2: low-saturation moody reveal so shape & color hints emerge.
        low_color = ImageEnhance.Color(image).enhance(0.38)
        contrasted = ImageEnhance.Contrast(low_color).enhance(1.28)
        return ImageEnhance.Brightness(contrasted).enhance(0.92)

    gray = ImageOps.autocontrast(image.convert("L"), cutoff=3)
    edges = gray.filter(ImageFilter.FIND_EDGES)
    edges = ImageOps.autocontrast(edges, cutoff=2)

    if stage == 0:
        # Stage 0: high-contrast obsidian silhouette with crisp warm-gold contours.
        smooth = gray.filter(ImageFilter.GaussianBlur(radius=1.8))
        hist = smooth.histogram()
        total = sum(hist)
        acc = 0
        threshold = 120
        for level, count in enumerate(hist):
            acc += count
            if acc >= total * 0.46:
                threshold = min(max(level, 65), 185)
                break
        mask = smooth.point(lambda p: 255 if p >= threshold else 0)
        base = ImageOps.colorize(mask, black="#101521", white="#d6c29d")
        edge_layer = ImageOps.colorize(edges, black="#000000", white="#e8b981")
        return Image.blend(base, edge_layer, alpha=0.22)

    # Stage 1: 4-band duotone shadow silhouette with sharp highlights (no original hue).
    poster = ImageOps.posterize(gray, 2)
    duotone = ImageOps.colorize(
        poster, black="#121826", mid="#4f5f7a", white="#e7d4b3"
    )
    edge_layer = ImageOps.colorize(edges, black="#121826", white="#f2ca8c")
    return Image.blend(duotone, edge_layer, alpha=0.18)


def render_distorted_artwork(
    raw_artwork: bytes,
    visual_mode: str,
    stage: int,
    focus: Tuple[float, float] = (0.5, 0.5),
    font_file: str = "",
) -> bytes:
    base = _open_artwork(raw_artwork)
    if visual_mode == "crop":
        distorted = _distort_crop(base, stage, focus)
    elif visual_mode == "mosaic":
        distorted = _distort_mosaic(base, stage)
    else:
        distorted = _distort_silhouette(base, stage)

    pad = 18
    header_h = 52
    width = ART_SIZE + pad * 2
    height = ART_SIZE + pad * 2 + header_h
    canvas = Image.new("RGB", (width, height), "#0f141d")
    draw = ImageDraw.Draw(canvas)

    draw.rounded_rectangle(
        (pad - 2, header_h + pad - 2, width - pad + 2, height - pad + 2),
        radius=12,
        outline="#bc8956",
        width=2,
    )
    canvas.paste(distorted, (pad, header_h + pad))

    try:
        fp = font_path(font_file)
    except FontUnavailable:
        fp = None

    if fp:
        title_font = ImageFont.truetype(fp, 22)
        badge_font = ImageFont.truetype(fp, 18)
        mode_name = VISUAL_MODE_NAMES.get(visual_mode, visual_mode)
        level = min(max(stage, 0), 2) + 1
        draw.text(
            (pad, 20),
            f"残图猜卡 · {mode_name}",
            font=title_font,
            fill="#f7f0e6",
        )
        badge = f"清晰度 {level}/3"
        badge_w = int(draw.textlength(badge, font=badge_font)) + 24
        bx1 = width - pad - badge_w
        draw.rounded_rectangle(
            (bx1, 16, width - pad, 48),
            radius=10,
            fill="#1b2638",
            outline="#bc8956",
            width=1,
        )
        draw.text(
            (bx1 + badge_w // 2, 32),
            badge,
            font=badge_font,
            anchor="mm",
            fill="#ffc178",
        )

    buffer = BytesIO()
    canvas.save(buffer, format="PNG")
    return buffer.getvalue()


def render_guess_leaderboard(
    group_label: str,
    rows: Sequence[Tuple[int, str, int, int, int, int]],
    font_file: str = "",
) -> bytes:
    """Render a dark Hearthstone-styled leaderboard PNG.

    Each row is (rank, player_name, score, correct, snipes, best_streak).
    """
    fp = font_path(font_file)
    title_font = ImageFont.truetype(fp, 34)
    sub_font = ImageFont.truetype(fp, 18)
    head_font = ImageFont.truetype(fp, 19)
    name_font = ImageFont.truetype(fp, 22)
    num_font = ImageFont.truetype(fp, 22)

    width = 760
    pad = 28
    header_h = 148
    col_header_h = 44
    row_h = 56
    footer_h = 42
    count = max(1, len(rows))
    height = header_h + col_header_h + count * (row_h + 8) + footer_h + 16

    image = Image.new("RGB", (width, height), "#0f141d")
    draw = ImageDraw.Draw(image)

    # Header card matching render.py aesthetic
    draw.rounded_rectangle(
        (pad, 20, width - pad, header_h - 10),
        radius=16,
        fill="#151d2a",
        outline="#4c4034",
        width=2,
    )
    draw.line((pad + 20, 21, 240, 21), fill="#bc8956", width=2)
    draw.text((pad + 22, 34), "基米炉石传说助手", font=sub_font, fill="#e8b981")
    draw.text(
        (pad + 22, 62),
        fit_text(draw, "炉石猜卡群排行榜", title_font, width - pad * 2 - 44),
        font=title_font,
        fill="#f7f0e6",
    )
    subtitle = f"{group_label} · 积分规则：0/1/2/3 线索答对分别得 4/3/2/1 分"
    draw.text(
        (width - pad - 22, 42),
        f"Top {len(rows)}",
        font=head_font,
        anchor="ra",
        fill="#ffc178",
    )
    draw.text(
        (pad + 22, 106),
        fit_text(draw, subtitle, sub_font, width - pad * 2 - 44),
        font=sub_font,
        fill="#9fb0c9",
    )

    # Column header strip
    y = header_h + 6
    col_rank = pad + 34
    col_name = pad + 88
    col_score = width - pad - 252
    col_correct = width - pad - 172
    col_snipes = width - pad - 96
    col_streak = width - pad - 26

    draw.text((col_rank, y + 18), "排名", font=head_font, anchor="mm", fill="#8d9ab2")
    draw.text((col_name, y + 18), "群友", font=head_font, anchor="lm", fill="#8d9ab2")
    draw.text((col_score, y + 18), "总分", font=head_font, anchor="mm", fill="#8d9ab2")
    draw.text((col_correct, y + 18), "答对", font=head_font, anchor="mm", fill="#8d9ab2")
    draw.text((col_snipes, y + 18), "秒杀", font=head_font, anchor="mm", fill="#8d9ab2")
    draw.text((col_streak, y + 18), "连胜", font=head_font, anchor="mm", fill="#8d9ab2")
    y += col_header_h

    rank_colors = {
        1: ("#ffc178", "#3a2915", "#e8b981"),
        2: ("#d4e4f7", "#1e2c3e", "#84c3ff"),
        3: ("#e3a982", "#332219", "#c98b60"),
    }

    for rank, player_name, score, correct, snipes, best_streak in rows:
        accent, badge_bg, border = rank_colors.get(
            rank, ("#eee9dd", "#1c222d", "#4e4234")
        )
        draw.rounded_rectangle(
            (pad, y, width - pad, y + row_h),
            radius=10,
            fill="#1c212b",
            outline=border,
            width=1,
        )
        draw.line((pad + 10, y + 1, width - pad - 10, y + 1), fill=accent, width=1)
        draw.rounded_rectangle(
            (pad + 14, y + 10, pad + 54, y + row_h - 10),
            radius=8,
            fill=badge_bg,
            outline=accent,
            width=1,
        )
        cy = y + row_h // 2
        draw.text((col_rank, cy), str(rank), font=num_font, anchor="mm", fill=accent)
        name_max_w = (col_score - 46) - col_name
        draw.text(
            (col_name, cy),
            fit_text(draw, player_name, name_font, name_max_w),
            font=name_font,
            anchor="lm",
            fill="#f7f0e6",
        )
        draw.text((col_score, cy), str(score), font=num_font, anchor="mm", fill="#ffda64")
        draw.text(
            (col_correct, cy), str(correct), font=num_font, anchor="mm", fill="#e6ecf5"
        )
        draw.text(
            (col_snipes, cy), str(snipes), font=num_font, anchor="mm", fill="#84c3ff"
        )
        draw.text(
            (col_streak, cy),
            str(best_streak),
            font=num_font,
            anchor="mm",
            fill="#dfa0ff",
        )
        y += row_h + 8

    draw.text(
        (pad, height - 30),
        "发送 /猜卡 开始新一局 · 秒杀指 0 线索直接猜中",
        font=sub_font,
        fill="#8d9ab2",
    )
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
