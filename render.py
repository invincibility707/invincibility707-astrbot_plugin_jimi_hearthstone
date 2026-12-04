import os
from collections import defaultdict
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Dict

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .deck_names import CLASSES
from .hearthstone_data import INITIAL_HEROES, Card, Deck
from .hs_fonts import draw_hs_stat_number, load_mana_crystal

RARITY_COLORS = {
    "RARE": "#84c3ff",
    "EPIC": "#dfa0ff",
    "LEGENDARY": "#ffc178",
}
CARD_HEIGHT = 57
COUNT_WIDTH = 62
HEADER_HEIGHT = 246
PORTRAIT_SIZE = 174
FONT_PATHS = (
    Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/msyh.ttc",
    Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/simhei.ttf",
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"),
    Path("/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc"),
    Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
    Path("/System/Library/Fonts/PingFang.ttc"),
    Path("/System/Library/Fonts/STHeiti Medium.ttc"),
)


class FontUnavailable(RuntimeError):
    """A font with Simplified Chinese glyphs is required to render a deck."""


@lru_cache(maxsize=1)
def font_path(configured_file: str = "") -> str:
    override = os.environ.get("JIMI_HEARTHSTONE_FONT")
    custom_paths = tuple(Path(path) for path in (configured_file, override) if path)
    paths = (*custom_paths, *FONT_PATHS)
    for path in paths:
        try:
            if path.is_file():
                ImageFont.truetype(str(path), 24)
                return str(path)
        except (OSError, ValueError):
            continue
    raise FontUnavailable


def fit_text(draw, text, font, width):
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text + "…"


def open_art(data):
    if not data:
        return None
    try:
        with Image.open(BytesIO(data)) as source:
            if source.width <= 1024 and source.height <= 1024:
                return source.convert("RGBA")
    except (OSError, Image.DecompressionBombError):
        pass
    return None


@lru_cache(maxsize=1)
def card_veil():
    # The left side stays dark enough for long names to overlap the illustration.
    veil = Image.new("RGBA", (256, 1))
    veil.putdata([(37, 34, 32, max(35, round(255 - x * 1.18))) for x in range(256)])
    return veil


def trim_tile_padding(art):
    # The CDN sometimes pads tiles with solid white columns, even inside the crop.
    width, height = art.size
    pixels = art.getdata()
    start = 0
    best_start, best_end = 0, 0
    for x in range(width):
        white = (
            sum(min(pixels[y * width + x]) >= 247 for y in range(height)) >= height - 2
        )
        if white:
            if x - start > best_end - best_start:
                best_start, best_end = start, x
            start = x + 1
    if width - start > best_end - best_start:
        best_start, best_end = start, width
    if best_end - best_start >= width // 2:
        return art.crop((best_start, 0, best_end, height))
    return art


def draw_card(image, x, y, width, item, card, tiles, fonts):
    card_id, count = item
    name_font, number_font, large_number_font = fonts
    row = Image.new("RGBA", (width, CARD_HEIGHT), "#252220")
    draw = ImageDraw.Draw(row)
    art = open_art(tiles.get(card.id)) if card else None
    if art is not None:
        art_width = min(width - COUNT_WIDTH - 64, 276)
        art = ImageOps.fit(
            trim_tile_padding(art),
            (art_width, CARD_HEIGHT - 4),
            Image.Resampling.LANCZOS,
        )
        veil = card_veil().resize(art.size, Image.Resampling.BILINEAR)
        art = Image.alpha_composite(art, veil)
        row.paste(art, (width - COUNT_WIDTH - art_width, 2), art)

    rarity = RARITY_COLORS.get(card.rarity if card else "", "#eee9dd")
    draw.rectangle((0, 0, width - 1, CARD_HEIGHT - 1), outline="#4e4234")
    draw.line((1, 1, width - COUNT_WIDTH - 1, 1), fill=rarity)
    draw.rectangle((width - COUNT_WIDTH, 2, width - 2, CARD_HEIGHT - 2), fill="#131111")
    draw.line(
        (width - COUNT_WIDTH, 3, width - COUNT_WIDTH, CARD_HEIGHT - 4), fill="#605144"
    )

    center_y = CARD_HEIGHT // 2 + 1
    crystal = load_mana_crystal((46, 48))
    if crystal is not None:
        row.alpha_composite(crystal, (6, (CARD_HEIGHT - crystal.height) // 2))
        draw = ImageDraw.Draw(row)
    else:
        draw.polygon(
            [(29, 8), (42, 14), (49, 28), (42, 43), (29, 50), (16, 43), (9, 28), (16, 14)],
            fill="#16365b",
            outline="#668bb0",
            width=2,
        )
        draw.polygon(
            [
                (29, 10),
                (40, 15),
                (45, 27),
                (38, 22),
                (29, 15),
                (18, 21),
                (13, 29),
                (18, 15),
            ],
            fill="#4284bc",
        )
    cost = str(card.cost) if card and card.cost is not None else "?"
    draw_hs_stat_number(
        row,
        29,
        CARD_HEIGHT / 2.0,
        cost,
        size=38,
        stroke_width=1.75,
        fill="#ffffff",
        stroke_fill="#000000",
        supersample=4,
        soft_shadow=True,
        soft_shadow_alpha=95,
        soft_shadow_radius=0.8,
        shadow_offset=(0, 1),
        fallback_path=getattr(large_number_font, "path", ""),
    )
    draw = ImageDraw.Draw(row)
    name = card.name if card else f"未知卡牌 #{card_id}"
    name = fit_text(draw, name, name_font, width - COUNT_WIDTH - 76)
    draw.text(
        (62, center_y),
        name,
        font=name_font,
        anchor="lm",
        fill=rarity,
        stroke_width=1,
        stroke_fill="#1a1715",
    )
    draw_hs_stat_number(
        row,
        width - COUNT_WIDTH / 2.0,
        CARD_HEIGHT / 2.0,
        str(count),
        size=30,
        stroke_width=1.5,
        fill="#ffda64",
        stroke_fill="#180d05",
        supersample=4,
        soft_shadow=True,
        soft_shadow_alpha=85,
        soft_shadow_radius=0.8,
        shadow_offset=(0, 1),
        fallback_path=getattr(large_number_font, "path", ""),
    )
    image.paste(row.convert("RGB"), (x, y))


def draw_header(image, deck, catalog, tiles, total, font, small_font):
    draw = ImageDraw.Draw(image)
    width = image.width
    padding = 28
    bottom = HEADER_HEIGHT - 19
    draw.rounded_rectangle(
        (padding, 22, width - padding, bottom),
        radius=16,
        fill="#151d2a",
        outline="#4c4034",
        width=2,
    )
    draw.line(
        (padding + 20, 23, min(240, width - padding - 20), 23), fill="#bc8956", width=2
    )

    class_id = deck.hero_class(catalog)
    hero = INITIAL_HEROES.get(class_id)
    portrait = open_art(tiles.get(hero[0])) if hero else None
    portrait_x = width - padding - 16 - PORTRAIT_SIZE
    if portrait is not None:
        portrait_y = 37
        size = (PORTRAIT_SIZE, PORTRAIT_SIZE)
        portrait = ImageOps.fit(portrait, size, Image.Resampling.LANCZOS)
        mask = Image.new("L", size)
        ImageDraw.Draw(mask).rounded_rectangle(
            (0, 0, PORTRAIT_SIZE - 1, PORTRAIT_SIZE - 1), radius=14, fill=255
        )
        image.paste(portrait, (portrait_x, portrait_y), mask)
        draw.rounded_rectangle(
            (
                portrait_x,
                portrait_y,
                portrait_x + PORTRAIT_SIZE - 1,
                portrait_y + PORTRAIT_SIZE - 1,
            ),
            radius=14,
            outline="#cb9b60",
            width=2,
        )
        initial_hero = catalog.get(hero[1])
        if initial_hero:
            caption = fit_text(draw, initial_hero.name, small_font, PORTRAIT_SIZE - 16)
            draw.rounded_rectangle(
                (
                    portrait_x + 5,
                    portrait_y + PORTRAIT_SIZE - 33,
                    portrait_x + PORTRAIT_SIZE - 6,
                    portrait_y + PORTRAIT_SIZE - 6,
                ),
                radius=7,
                fill="#151d2a",
            )
            draw.text(
                (portrait_x + PORTRAIT_SIZE // 2, portrait_y + PORTRAIT_SIZE - 20),
                caption,
                font=small_font,
                anchor="mm",
                fill="#f2e4d0",
            )

    left = padding + 21
    right = portrait_x - 20 if portrait is not None else width - padding - 21
    text_width = right - left
    class_name = CLASSES.get(class_id, "")
    fallback_title = f"{class_name}{deck.format}卡组"
    title = deck.title or fallback_title
    name, separator, details = title.partition(" · 传说第 ")
    title_font = ImageFont.truetype(font, 43 if width > 800 else 34)
    detail_size = 21 if width > 800 else 18
    draw.text((left, 45), "基米炉石传说助手", font=small_font, fill="#e8b981")
    draw.text(
        (left, 77),
        fit_text(draw, name, title_font, text_width),
        font=title_font,
        fill="#f7f0e6",
    )
    if separator:
        detail_text = f"传说第 {details}"
        detail_font = ImageFont.truetype(font, detail_size)
        while (
            detail_size > 14
            and draw.textlength(detail_text, font=detail_font) > text_width
        ):
            detail_size -= 1
            detail_font = ImageFont.truetype(font, detail_size)
        draw.text(
            (left, 143),
            fit_text(draw, detail_text, detail_font, text_width),
            font=detail_font,
            fill="#d5c3ac",
        )
    subtitle = " · ".join(
        part for part in (deck.format, class_name, f"{total} 张") if part
    )
    draw.text((left, 187), subtitle, font=small_font, fill="#c4cbd7")


def card_order(item, catalog):
    card = catalog.get(item[0])
    cost = card.cost if card and card.cost is not None else 999
    return cost, card.name if card else "", item[0]


def render_deck(
    deck: Deck, catalog: Dict[int, Card], tiles: Dict[str, bytes], font_file: str = ""
) -> bytes:
    font = font_path(font_file)
    name_font = ImageFont.truetype(font, 24)
    small_font = ImageFont.truetype(font, 19)
    fonts = (name_font, small_font, ImageFont.truetype(font, 30))
    cards = sorted(deck.cards, key=lambda item: card_order(item, catalog))
    sideboards = defaultdict(list)
    for card_id, count, owner in deck.sideboards:
        sideboards[owner].append((card_id, count))

    columns = 2 if len(cards) > 16 else 1
    rows = (len(cards) + columns - 1) // columns
    padding, gap, row_width, row_height = 28, 16, 520, CARD_HEIGHT + 6
    width = padding * 2 + row_width * columns + gap * (columns - 1)
    y = HEADER_HEIGHT
    side_height = sum(
        47 + ((len(items) + columns - 1) // columns) * row_height
        for items in sideboards.values()
    )
    height = y + rows * row_height + side_height + 46
    image = Image.new("RGB", (width, height), "#0f141d")
    draw = ImageDraw.Draw(image)
    draw_header(image, deck, catalog, tiles, sum(n for _, n in cards), font, small_font)

    def draw_rows(items, row_count, top):
        for index, (card_id, count) in enumerate(items):
            col, row = divmod(index, row_count)
            draw_card(
                image,
                padding + col * (row_width + gap),
                top + row * row_height,
                row_width,
                (card_id, count),
                catalog.get(card_id),
                tiles,
                fonts,
            )

    draw_rows(cards, rows, y)
    y += rows * row_height
    for owner, items in sideboards.items():
        owner_name = catalog[owner].name if owner in catalog else f"#{owner}"
        heading = fit_text(draw, f"备牌 · {owner_name}", name_font, width - 2 * padding)
        draw.text((padding, y + 12), heading, font=name_font, fill="#dfa758")
        y += 47
        side_rows = (len(items) + columns - 1) // columns
        draw_rows(
            sorted(items, key=lambda item: card_order(item, catalog)), side_rows, y
        )
        y += side_rows * row_height

    draw.text(
        (padding, y + 10), "卡牌资料 HearthstoneJSON", font=small_font, fill="#8d9ab2"
    )
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
