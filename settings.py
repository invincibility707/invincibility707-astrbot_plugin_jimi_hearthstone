from collections.abc import Mapping
from dataclasses import dataclass
from typing import Tuple

from .schedule_utils import parse_schedule_times, parse_target_groups


def _group(config, name):
    value = config.get(name)
    return value if isinstance(value, Mapping) else {}


def _choice(group, key, default, options):
    value = group.get(key)
    return value if value in options else default


def _integer(group, key, default, minimum, maximum):
    value = group.get(key)
    return min(max(value, minimum), maximum) if type(value) is int else default


def _flag(group, key, default: bool = True):
    value = group.get(key)
    return value if isinstance(value, bool) else default


def _text(group, key):
    value = group.get(key)
    return value.strip() if isinstance(value, str) else ""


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
    schedule_enabled: bool = False
    schedule_groups: Tuple[str, ...] = ()
    schedule_times: Tuple[str, ...] = ()
    schedule_duplicate_times: Tuple[str, ...] = ()
    schedule_invalid_times: Tuple[str, ...] = ()
    schedule_filter_args: str = ""
    schedule_platform_id: str = ""
    schedule_message_prefix: str = ""
    guess_enabled: bool = True
    guess_default_pool: str = "热门"
    guess_wrong_per_hint: int = 3
    guess_timeout_seconds: int = 180
    guess_use_llm_riddle: bool = True
    pack_enabled: bool = True
    pack_cooldown_seconds: int = 5
    yogg_enabled: bool = True
    yogg_default_spells: int = 10
    yogg_cooldown_seconds: int = 5
    diy_enabled: bool = True
    diy_cooldown_seconds: int = 15
    tf_enabled: bool = True
    tf_vote_seconds: int = 25
    tf_cooldown_seconds: int = 15
    roast_enabled: bool = True
    roast_cooldown_seconds: int = 15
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
        schedule = _group(config, "random_deck_schedule")
        guess = _group(config, "card_guess")
        pack = _group(config, "pack_sim")
        yogg = _group(config, "yogg_cinema")
        diy = _group(config, "diy_workshop")
        tf = _group(config, "true_false")
        roast = _group(config, "deck_roast")
        deck = _group(config, "deck_image")
        card = _group(config, "card_image")
        cache = _group(config, "cache")
        schedule_times, duplicate_times, invalid_times = parse_schedule_times(
            schedule.get("times")
        )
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
            schedule_enabled=_flag(schedule, "enabled", default=False),
            schedule_groups=parse_target_groups(schedule.get("groups")),
            schedule_times=schedule_times,
            schedule_duplicate_times=duplicate_times,
            schedule_invalid_times=invalid_times,
            schedule_filter_args=_text(schedule, "filter_args"),
            schedule_platform_id=_text(schedule, "platform_id"),
            schedule_message_prefix=_text(schedule, "message_prefix"),
            guess_enabled=_flag(guess, "enabled", default=True),
            guess_default_pool=_choice(
                guess,
                "default_pool",
                defaults.guess_default_pool,
                ("热门", "标准", "狂野", "传说", "全卡池"),
            ),
            guess_wrong_per_hint=_integer(
                guess, "wrong_guesses_per_hint", defaults.guess_wrong_per_hint, 1, 10
            ),
            guess_timeout_seconds=_integer(
                guess, "timeout_seconds", defaults.guess_timeout_seconds, 30, 600
            ),
            guess_use_llm_riddle=_flag(guess, "use_llm_riddle", default=True),
            pack_enabled=_flag(pack, "enabled", default=True),
            pack_cooldown_seconds=_integer(
                pack, "cooldown_seconds", defaults.pack_cooldown_seconds, 0, 300
            ),
            yogg_enabled=_flag(yogg, "enabled", default=True),
            yogg_default_spells=_integer(
                yogg, "default_spells", defaults.yogg_default_spells, 1, 20
            ),
            yogg_cooldown_seconds=_integer(
                yogg, "cooldown_seconds", defaults.yogg_cooldown_seconds, 0, 300
            ),
            diy_enabled=_flag(diy, "enabled", default=True),
            diy_cooldown_seconds=_integer(
                diy, "cooldown_seconds", defaults.diy_cooldown_seconds, 0, 300
            ),
            tf_enabled=_flag(tf, "enabled", default=True),
            tf_vote_seconds=_integer(
                tf, "vote_seconds", defaults.tf_vote_seconds, 10, 120
            ),
            tf_cooldown_seconds=_integer(
                tf, "cooldown_seconds", defaults.tf_cooldown_seconds, 0, 300
            ),
            roast_enabled=_flag(roast, "enabled", default=True),
            roast_cooldown_seconds=_integer(
                roast, "cooldown_seconds", defaults.roast_cooldown_seconds, 0, 300
            ),
            show_hero=_flag(deck, "show_hero"),
            show_card_art=_flag(deck, "show_card_art"),
            font_file=_text(deck, "font_file"),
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
