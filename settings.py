from collections.abc import Mapping
from dataclasses import dataclass


def _group(config, name):
    value = config.get(name)
    return value if isinstance(value, Mapping) else {}


def _choice(group, key, default, options):
    value = group.get(key)
    return value if value in options else default


def _integer(group, key, default, minimum, maximum):
    value = group.get(key)
    return min(max(value, minimum), maximum) if type(value) is int else default


def _flag(group, key):
    value = group.get(key)
    return value if isinstance(value, bool) else True


@dataclass(frozen=True)
class Settings:
    default_mode: str = "标准"
    default_period: str = "7天"
    page_size: int = 5
    include_deck_images: bool = True
    qq_forward: bool = True
    include_source_link: bool = True
    random_default_mode: str = "全部"
    random_default_period: str = "30天"
    random_include_deck_images: bool = True
    random_include_source_link: bool = True
    show_hero: bool = True
    show_card_art: bool = True
    font_file: str = ""
    card_image_language: str = "auto"
    include_derived_cards: bool = True
    derived_forward_threshold: int = 2
    leaderboard_concurrency: int = 2
    catalog_ttl_minutes: int = 60
    catalog_stale_minutes: int = 1440
    artwork_ttl_minutes: int = 1440
    artwork_max_entries: int = 256
    artwork_max_mib: int = 32
    deck_pool_ttl_minutes: int = 15

    @classmethod
    def from_config(cls, config):
        config = config if isinstance(config, Mapping) else {}
        defaults = cls()
        board = _group(config, "leaderboard")
        random_deck = _group(config, "random_deck")
        deck = _group(config, "deck_image")
        card = _group(config, "card_image")
        cache = _group(config, "cache")
        font = deck.get("font_file", "")
        return cls(
            default_mode=_choice(
                board, "default_mode", defaults.default_mode, ("标准", "狂野")
            ),
            default_period=_choice(
                board, "default_period", defaults.default_period, ("1天", "7天", "30天")
            ),
            page_size=_integer(board, "page_size", defaults.page_size, 1, 5),
            include_deck_images=_flag(board, "include_deck_images"),
            qq_forward=_flag(board, "qq_forward"),
            include_source_link=_flag(board, "include_source_link"),
            random_default_mode=_choice(
                random_deck,
                "default_mode",
                defaults.random_default_mode,
                ("全部", "标准", "狂野"),
            ),
            random_default_period=_choice(
                random_deck,
                "default_period",
                defaults.random_default_period,
                ("1天", "7天", "30天", "90天"),
            ),
            random_include_deck_images=_flag(random_deck, "include_deck_images"),
            random_include_source_link=_flag(random_deck, "include_source_link"),
            show_hero=_flag(deck, "show_hero"),
            show_card_art=_flag(deck, "show_card_art"),
            font_file=font.strip() if isinstance(font, str) else "",
            card_image_language=_choice(
                card, "language", defaults.card_image_language, ("auto", "zhCN", "enUS")
            ),
            include_derived_cards=_flag(card, "include_derived_cards"),
            derived_forward_threshold=_integer(
                card,
                "derived_forward_threshold",
                defaults.derived_forward_threshold,
                0,
                50,
            ),
            leaderboard_concurrency=_integer(
                board, "concurrency", defaults.leaderboard_concurrency, 1, 8
            ),
            catalog_ttl_minutes=_integer(
                cache, "catalog_ttl_minutes", defaults.catalog_ttl_minutes, 0, 1440
            ),
            catalog_stale_minutes=_integer(
                cache, "catalog_stale_minutes", defaults.catalog_stale_minutes, 0, 10080
            ),
            artwork_ttl_minutes=_integer(
                cache, "artwork_ttl_minutes", defaults.artwork_ttl_minutes, 0, 10080
            ),
            artwork_max_entries=_integer(
                cache, "artwork_max_entries", defaults.artwork_max_entries, 0, 512
            ),
            artwork_max_mib=_integer(
                cache, "artwork_max_mib", defaults.artwork_max_mib, 0, 64
            ),
            deck_pool_ttl_minutes=_integer(
                cache,
                "deck_pool_ttl_minutes",
                defaults.deck_pool_ttl_minutes,
                0,
                1440,
            ),
        )
