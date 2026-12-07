import asyncio
import random
import re
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from pathlib import Path
from time import monotonic
from typing import Dict, List, Optional, Set, Tuple

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import Image, Node, Nodes, Plain
from astrbot.api.star import Context, Star

try:
    from astrbot.api.star import StarTools
except ImportError:
    StarTools = None

from .deck_roast import (
    audit_deck,
    format_deck_roast_message,
    generate_deck_roast,
)
from .diy_card import generate_diy_card, generate_diy_review
from .diy_render import render_diy_card
from .fun_store import PackPityStore, TrueFalseStore
from .guess_card import (
    POINTS_BY_STAGE,
    VISUAL_MODE_NAMES,
    VISUAL_MODES,
    GuessCatalogIndex,
    build_clue_1,
    build_clue_2,
    build_clue_3,
    build_guess_catalog_index,
    build_llm_riddle_prompts,
    extract_llm_text,
    guess_usage,
    is_correct_guess,
    is_valid_guess_attempt,
    parse_guess_start_args,
    sanitize_llm_riddle,
    select_guess_pool,
)
from .guess_render import render_distorted_artwork, render_guess_leaderboard
from .guess_store import GuessLeaderboardStore
from .hearthstone_data import (
    CHINA_TIME,
    DAYS,
    FORMATS,
    INITIAL_HEROES,
    Card,
    Deck,
    DeckEntry,
    HearthstoneData,
    InvalidDeck,
    SourceError,
    decode_deck,
    name_key,
    run_in_thread,
)
from .menu_render import format_help_menu_text, render_help_menu
from .pack_render import render_five_packs, render_single_pack
from .pack_sim import (
    build_packable_pools,
    format_luck_report,
    open_packs,
    resolve_pack_selection,
)
from .random_decks import (
    RANDOM_DAYS,
    DeckCandidate,
    describe_query,
    parse_random_deck_args,
    random_deck_usage,
)
from .render import FontUnavailable, render_deck
from .schedule_utils import next_scheduled_run, resolve_group_umos
from .settings import Settings
from .true_false import (
    TrueFalseChallenge,
    generate_true_false_challenge,
    parse_tf_vote,
    select_obscure_candidates,
)
from .yogg_render import render_yogg_duel_report, render_yogg_solo_report
from .yogg_sim import (
    collect_yogg_spells,
    simulate_yogg_duel,
    simulate_yogg_solo,
)

PLUGIN_NAME = "基米炉石传说助手"
PLUGIN_ID = "astrbot_plugin_jimi_hearthstone"
RECENT_PICKS_MAX_SESSIONS = 128
RECENT_PICKS_PER_SESSION = 5
RECENT_GUESS_PER_SESSION = 15
RANDOM_DECK_MAX_ATTEMPTS = 5
GUESS_ART_MAX_ATTEMPTS = 5
GUESS_SKIP_PROTECT_SECONDS = 20.0
GUESS_LLM_TIMEOUT_SECONDS = 8.0
GUESS_LLM_WAIT_SECONDS = 1.5
SCHEDULE_MAX_SLEEP_SECONDS = 30.0
SCHEDULE_SEND_DELAY_RANGE = (1.5, 3.0)
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")


def _resolve_plugin_data_dir() -> Optional[Path]:
    if StarTools is None:
        return None
    try:
        return Path(StarTools.get_data_dir(PLUGIN_ID))
    except Exception as exc:
        logger.warning(f"{PLUGIN_NAME}获取官方数据目录失败，猜卡排行榜仅保存在内存中：{exc}")
        return None


@dataclass
class GuessSession:
    session_key: Tuple[str, str, str]
    reply_umo: str
    group_id: str
    starter_id: str
    starter_name: str
    card: Card
    in_standard: bool
    english_name: str
    pool_mode: str
    visual_mode: str
    focus: Tuple[float, float]
    artwork_bytes: bytes
    started_at: float
    stage: int = 0
    wrong_count: int = 0
    wrong_since_hint: int = 0
    llm_riddle: Optional[str] = None
    riddle_task: Optional[asyncio.Task] = None
    timeout_task: Optional[asyncio.Task] = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    finished: bool = False


@dataclass
class TrueFalseSession:
    session_key: Tuple[str, str, str]
    reply_umo: str
    group_id: str
    starter_id: str
    starter_name: str
    challenge: TrueFalseChallenge
    started_at: float
    votes: Dict[str, Tuple[str, bool]] = field(default_factory=dict)
    timeout_task: Optional[asyncio.Task] = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    finished: bool = False


def command_body(event: AstrMessageEvent) -> str:
    # AstrBot 负责匹配命令，保留原消息可读取多词卡名和游戏复制的多行套牌。
    parts = event.get_message_str().split(maxsplit=1)
    return parts[1].strip() if len(parts) == 2 else ""


class JimiHearthstone(Star):
    def __init__(self, context: Context, config: Optional[AstrBotConfig] = None):
        super().__init__(context)
        self.settings = Settings.from_config(config)
        self.data = HearthstoneData(self.settings)
        self._leaderboard_slots = asyncio.Semaphore(
            self.settings.leaderboard_concurrency
        )
        self._deck_list_usage = (
            "/炉石卡组榜（或 /卡组榜）[标准|狂野] [1天|7天|30天] [页码]\n"
            f"默认查询{self.settings.default_mode}近 {DAYS[self.settings.default_period]} 天的第 1 页"
        )
        self._random_deck_usage = random_deck_usage(
            self.settings.random_default_mode,
            RANDOM_DAYS[self.settings.random_default_period],
        )
        self._guess_usage = guess_usage(self.settings.guess_default_pool)
        self._recent_random_picks: OrderedDict = OrderedDict()
        self._recent_guess_cards: OrderedDict = OrderedDict()
        self._guess_sessions: Dict[Tuple[str, str, str], GuessSession] = {}
        self._guess_index_cache: Optional[
            Tuple[int, int, GuessCatalogIndex]
        ] = None
        data_dir = _resolve_plugin_data_dir()
        self._guess_store = GuessLeaderboardStore(data_dir)
        self._pack_store = PackPityStore(data_dir)
        self._tf_store = TrueFalseStore(data_dir)
        self._tf_sessions: Dict[Tuple[str, str, str], TrueFalseSession] = {}
        self._cooldowns: Dict[Tuple[str, str], float] = {}
        self._terminated = False
        self._scheduler_task: Optional[asyncio.Task] = None
        self._schedule_send_delay = SCHEDULE_SEND_DELAY_RANGE
        self._log_schedule_config_warnings()
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            self._start_scheduler()

    @staticmethod
    def _now() -> datetime:
        return datetime.now(CHINA_TIME)

    def _should_run_scheduler(self) -> bool:
        return bool(
            self.settings.schedule_enabled
            and self.settings.schedule_groups
            and self.settings.schedule_times
        )

    def _log_schedule_config_warnings(self):
        if self.settings.schedule_duplicate_times:
            dup = "、".join(self.settings.schedule_duplicate_times)
            logger.warning(f"{PLUGIN_NAME}定时随机卡组存在重复时间，已自动去重：{dup}")
        if self.settings.schedule_invalid_times:
            bad = "、".join(self.settings.schedule_invalid_times)
            logger.warning(
                f"{PLUGIN_NAME}定时随机卡组存在无效时间格式（应为 HH:MM），已忽略：{bad}"
            )
        if not self.settings.schedule_enabled:
            return
        if not self.settings.schedule_groups:
            logger.warning(
                f"{PLUGIN_NAME}已开启定时随机卡组，但目标群聊为空，将不会向任何群聊发送。"
            )
        if not self.settings.schedule_times:
            logger.warning(
                f"{PLUGIN_NAME}已开启定时随机卡组，但未配置有效的发送时间。"
            )
        if self.settings.schedule_filter_args:
            _, error = parse_random_deck_args(
                self.settings.schedule_filter_args.split(),
                self.settings.random_default_mode,
                RANDOM_DAYS[self.settings.random_default_period],
            )
            if error:
                first_line = error.splitlines()[0]
                logger.warning(
                    f"{PLUGIN_NAME}定时随机卡组筛选条件无效（{self.settings.schedule_filter_args}）：{first_line}"
                )

    def _start_scheduler(self):
        if self._terminated or not self._should_run_scheduler():
            return
        if self._scheduler_task is not None and not self._scheduler_task.done():
            return
        self._scheduler_task = asyncio.create_task(self._scheduler_loop())

    async def initialize(self):
        self._start_scheduler()

    @filter.on_astrbot_loaded()
    async def on_astrbot_loaded(self):
        self._start_scheduler()

    def _active_platforms(self) -> list:
        manager = getattr(self.context, "platform_manager", None)
        if manager is None:
            return []
        get_insts = getattr(manager, "get_insts", None)
        if callable(get_insts):
            return list(get_insts())
        return list(getattr(manager, "platform_insts", ()) or ())

    @staticmethod
    def _format_deck_text(entry: DeckEntry, include_source_link: bool) -> str:
        text = f"{entry.date:%m-%d %H:%M} · {entry.title}"
        if include_source_link:
            text += f" · · {entry.url}"
        return text

    def _record_random_pick(self, session_key: str, post_id: int):
        recent = self._recent_random_picks.get(session_key)
        if recent is None:
            recent = deque(maxlen=RECENT_PICKS_PER_SESSION)
            self._recent_random_picks[session_key] = recent
        recent.append(post_id)
        self._recent_random_picks.move_to_end(session_key)
        while len(self._recent_random_picks) > RECENT_PICKS_MAX_SESSIONS:
            self._recent_random_picks.popitem(last=False)

    async def _deck_art(
        self, decks: List[Deck]
    ) -> Tuple[Dict[int, Card], Dict[str, bytes]]:
        catalog = await self.data.catalog()
        asset_ids = set()
        if self.settings.show_card_art:
            card_ids = {
                item[0] for deck in decks for item in (*deck.cards, *deck.sideboards)
            }
            asset_ids.update(
                catalog[card_id].id for card_id in card_ids if card_id in catalog
            )
        if self.settings.show_hero:
            for deck in decks:
                hero = INITIAL_HEROES.get(deck.hero_class(catalog))
                if hero:
                    asset_ids.add(hero[0])
        tiles = await self.data.tiles(asset_ids) if asset_ids else {}
        return catalog, tiles

    @filter.command("炉石", alias={"炉石帮助", "炉石菜单"})
    async def hearthstone_help(self, event: AstrMessageEvent):
        """查看基米炉石传说助手的图形化功能菜单。"""
        try:
            picture = await run_in_thread(
                render_help_menu, self.settings, self.settings.font_file
            )
        except (FontUnavailable, OSError) as exc:
            logger.warning(f"炉石功能菜单图渲染失败，降级为文本：{exc}")
            yield event.plain_result(format_help_menu_text(self.settings))
            return
        yield event.chain_result([Image.fromBytes(picture)])
        del picture

    @filter.command("炉石卡组", alias={"查卡组", "看卡组", "解析卡组"})
    async def deck_image(self, event: AstrMessageEvent):
        """将卡组代码转换成包含主牌和备牌的图片。"""
        body = command_body(event)
        if not body:
            yield event.plain_result("用法：/炉石卡组 <卡组代码>（也支持 /查卡组 <卡组代码>）")
            return

        try:
            deck = decode_deck(body)
            catalog, tiles = await self._deck_art([deck])
            picture = await run_in_thread(
                render_deck, deck, catalog, tiles, self.settings.font_file
            )
        except InvalidDeck:
            yield event.plain_result("无法识别卡组代码，请从游戏里重新复制后发送。")
            return
        except FontUnavailable:
            logger.warning("基米炉石传说助手缺少可用的中文字体")
            yield event.plain_result(
                "卡组出图需要中文字体，请联系管理员检查插件安装说明。"
            )
            return
        except (SourceError, OSError) as exc:
            logger.warning(f"炉石卡组资料查询失败：{exc}")
            yield event.plain_result("暂时无法读取炉石卡牌资料，请稍后再试。")
            return

        yield event.chain_result([Image.fromBytes(picture)])

    @filter.command("炉石单卡", alias={"查卡", "查单卡", "单卡", "搜卡"})
    async def card_image(self, event: AstrMessageEvent):
        """按简体中文或英文卡名查询单卡及衍生卡图片。"""
        name = command_body(event)
        if not name or len(name) > 100:
            yield event.plain_result(
                "用法：/炉石单卡 <卡名>（也支持 /查卡、/查单卡），例如 /查卡 雷诺·杰克逊"
            )
            return

        try:
            catalog = await self.data.catalog()
            cards = await self.data.find_cards(name, catalog)
            if not cards:
                yield event.plain_result(f"未找到「{name}」，请检查卡名。")
                return
            if len(cards) > 1:
                names = "、".join(card.name for card in cards)
                yield event.plain_result(f"找到多张卡牌，请用完整卡名查询：\n{names}")
                return
            card = cards[0]
            picture = await self.data.card_image(card.id)
        except SourceError as exc:
            logger.warning(f"炉石单卡查询失败：{exc}")
            yield event.plain_result("暂时无法获取卡牌资料或图片，请稍后再试。")
            return

        if picture is None:
            yield event.plain_result(f"找到了「{card.name}」，卡图暂未收录。")
            return
        main_image = Image.fromBytes(picture)
        del picture
        if not self.settings.include_derived_cards:
            yield event.chain_result([main_image])
            return

        derived = await self.data.derived_cards(card, catalog)
        del catalog

        portraits = []
        # Download in order to bound temporary image bytes even for large token pools.
        for item in derived:
            try:
                image = await self.data.card_image(item.id, resolution=256)
            except SourceError as exc:
                logger.warning(f"炉石衍生卡图片查询失败（{item.id}）：{exc}")
                continue
            if image is not None:
                portraits.append((item.name, Image.fromBytes(image)))
                del image

        if (
            event.get_platform_name() == "aiocqhttp"
            and len(portraits) > self.settings.derived_forward_threshold
        ):
            nodes = [
                Node(
                    uin=event.get_self_id(),
                    name=PLUGIN_NAME,
                    content=[Plain(title), image],
                )
                for title, image in [(card.name, main_image), *portraits]
            ]
            try:
                await event.send(MessageChain([Nodes(nodes)]))
                return
            except Exception as exc:
                logger.warning(f"QQ 单卡衍生卡合并转发发送失败：{exc}")

        yield event.chain_result([main_image, *(image for _, image in portraits)])

    @filter.command("炉石卡组榜", alias={"卡组榜", "查卡组榜"})
    async def recent_decks(self, event: AstrMessageEvent):
        """查询近 1、7 或 30 天发布的标准或狂野卡组。"""
        args = command_body(event).split()
        defaults = [self.settings.default_mode, self.settings.default_period, "1"]
        if len(args) > len(defaults):
            yield event.plain_result(self._deck_list_usage)
            return
        mode, period, page_text = args + defaults[len(args) :]
        if not (
            mode in FORMATS
            and period in DAYS
            and page_text.isascii()
            and page_text.isdecimal()
            and len(page_text) <= 4
        ):
            yield event.plain_result(self._deck_list_usage)
            return
        days = DAYS[period]
        page = int(page_text)
        if page < 1:
            yield event.plain_result("页码从 1 开始。")
            return

        if self._leaderboard_slots.locked():
            yield event.plain_result("卡组榜查询繁忙，请稍后再试。")
            return
        async with self._leaderboard_slots:
            replies = self._recent_decks(event, mode, days, page)
            try:
                async for reply in replies:
                    yield reply
            finally:
                await replies.aclose()

    async def _recent_decks(
        self, event: AstrMessageEvent, mode: str, days: int, page: int
    ):
        try:
            result = await self.data.recent_decks(mode, days, page)
        except SourceError as exc:
            logger.warning(f"炉石近期卡组查询失败：{exc}")
            yield event.plain_result("暂时无法查询近期卡组，请稍后再试。")
            return

        if not result.entries:
            message = f"最近 {days} 天没有查到{mode}卡组。"
            if page > 1 and result.pages:
                message = (
                    f"最近 {days} 天的{mode}卡组共 {result.pages} 页，请重新输入页码。"
                )
            yield event.plain_result(message)
            return

        decks: List[Tuple[DeckEntry, Deck]] = []
        failures = []
        for entry in result.entries:
            try:
                deck = decode_deck(entry.code)
            except InvalidDeck:
                failures.append(f"「{entry.title}」的卡组代码缺失或无法解析")
            else:
                decks.append((entry, replace(deck, title=entry.title)))

        if not decks:
            yield event.plain_result("未能获取可用卡组：" + "；".join(failures))
            return

        header = (
            f"{mode}卡组 · 近 {days} 天 · 第 {page}/{result.pages} 页\n"
            "来源 Hearthstone-Decks.net，时间为北京时间"
        )
        if page < result.pages:
            header += f"\n下一页：/炉石卡组榜 {mode} {days}天 {page + 1}"

        use_forward = (
            self.settings.qq_forward and event.get_platform_name() == "aiocqhttp"
        )
        cards = []
        catalog, tiles = {}, {}
        if self.settings.include_deck_images:
            try:
                catalog, tiles = await self._deck_art([deck for _, deck in decks])
            except SourceError as exc:
                logger.warning(f"炉石榜单卡牌资料查询失败：{exc}")
                yield event.plain_result(
                    "暂时无法读取卡牌资料来生成榜单图片，请稍后再试。"
                )
                return

        for entry, deck in decks:
            text = self._format_deck_text(entry, self.settings.include_source_link)
            if not use_forward:
                text = "\n\n" + text
            content = [Plain(f"{text}\n\n{entry.code}")]
            if self.settings.include_deck_images:
                try:
                    picture = await run_in_thread(
                        render_deck, deck, catalog, tiles, self.settings.font_file
                    )
                except FontUnavailable:
                    logger.warning(f"{PLUGIN_NAME}缺少可用的中文字体")
                    yield event.plain_result(
                        "榜单出图需要中文字体，请联系管理员检查插件安装说明。"
                    )
                    return
                except OSError as exc:
                    logger.warning(f"炉石榜单出图失败（{entry.url}）：{exc}")
                    failures.append(f"「{entry.title}」的卡组图片生成失败")
                    continue
                content.append(Image.fromBytes(picture))
                del picture
            cards.append(content)

        # Only the forward message payload is needed while waiting for QQ.
        del catalog, tiles
        if cards and use_forward:
            nodes = [
                Node(uin=event.get_self_id(), name=PLUGIN_NAME, content=content)
                for content in ([Plain(header)], *cards)
            ]
            try:
                await event.send(MessageChain([Nodes(nodes)]))
            except Exception as exc:
                logger.warning(f"QQ 炉石卡组榜合并转发发送失败：{exc}")
                yield event.plain_result(
                    "卡组榜已生成，但 QQ 聊天记录发送失败，请稍后再试。"
                )
                return
        elif cards:
            yield event.chain_result(
                [Plain(header), *(part for card in cards for part in card)]
            )

        if failures:
            prefix = "部分卡组获取失败：" if cards else "未能获取可用卡组："
            yield event.plain_result(prefix + "；".join(failures))

    async def _pick_random_deck(
        self,
        candidates: List[DeckCandidate],
        session_key: str,
        exclude_ids: Optional[Set[int]] = None,
    ) -> Tuple[Optional[Tuple[int, DeckEntry, Deck]], Optional[SourceError]]:
        recent = self._recent_random_picks.get(session_key)
        excluded = exclude_ids or set()
        primary = [
            item
            for item in candidates
            if (not recent or item.post_id not in recent)
            and item.post_id not in excluded
        ]
        secondary = [
            item
            for item in candidates
            if (not recent or item.post_id not in recent)
            and item.post_id in excluded
        ]
        stale = [item for item in candidates if recent and item.post_id in recent]
        random.shuffle(primary)
        random.shuffle(secondary)
        random.shuffle(stale)
        ordered = primary + secondary + stale

        last_source_error: Optional[SourceError] = None
        for candidate in ordered[:RANDOM_DECK_MAX_ATTEMPTS]:
            try:
                entry = await self.data.deck_entry_by_id(
                    candidate.post_id, candidate.mode
                )
            except SourceError as exc:
                last_source_error = exc
                logger.warning(
                    f"炉石随机卡组详情查询失败（{candidate.url}）：{exc}"
                )
                continue
            try:
                deck = decode_deck(entry.code)
            except InvalidDeck:
                logger.warning(
                    f"炉石随机卡组代码无效或缺失（{candidate.url}），尝试重抽"
                )
                continue
            return (candidate.post_id, entry, replace(deck, title=entry.title)), None
        return None, last_source_error

    async def _build_random_deck_content(
        self, entry: DeckEntry, deck: Deck, *, prefix: str = ""
    ) -> Tuple[Optional[list], Optional[str]]:
        text = self._format_deck_text(entry, self.settings.random_include_source_link)
        if prefix:
            text = f"{prefix}\n{text}"
        content: list = [Plain(f"{text}\n\n{entry.code}")]
        if self.settings.random_include_deck_images:
            try:
                catalog, tiles = await self._deck_art([deck])
            except SourceError as exc:
                logger.warning(f"炉石随机卡组卡牌资料查询失败：{exc}")
                return None, "暂时无法读取卡牌资料来生成卡组图片，请稍后再试。"
            try:
                picture = await run_in_thread(
                    render_deck, deck, catalog, tiles, self.settings.font_file
                )
            except FontUnavailable:
                logger.warning(f"{PLUGIN_NAME}缺少可用的中文字体")
                return None, "卡组出图需要中文字体，请联系管理员检查插件安装说明。"
            except OSError as exc:
                logger.warning(f"炉石随机卡组出图失败（{entry.url}）：{exc}")
                return None, "卡组图片生成失败，请稍后再试。"
            finally:
                del catalog, tiles
            content.append(Image.fromBytes(picture))
            del picture
        return content, None

    @filter.command("随机卡组", alias={"炉石随机卡组"})
    async def random_deck(self, event: AstrMessageEvent):
        """随机抽取一套符合条件的近期炉石卡组。"""
        query, error = parse_random_deck_args(
            command_body(event).split(),
            self.settings.random_default_mode,
            RANDOM_DAYS[self.settings.random_default_period],
        )
        if error or query is None:
            yield event.plain_result(error or self._random_deck_usage)
            return

        try:
            candidates = await self.data.random_deck_candidates(query)
        except SourceError as exc:
            logger.warning(f"炉石随机卡组列表查询失败：{exc}")
            yield event.plain_result("暂时无法查询近期卡组，请稍后再试。")
            return

        if not candidates:
            yield event.plain_result(
                f"没有找到{describe_query(query)}，可以放宽筛选条件或扩大时间范围再试。"
            )
            return

        session_key = getattr(event, "unified_msg_origin", None) or ""
        chosen, last_source_error = await self._pick_random_deck(
            candidates, session_key
        )
        if chosen is None:
            if last_source_error is not None:
                yield event.plain_result("暂时无法获取随机卡组详情，请稍后再试。")
            else:
                yield event.plain_result("抽到的卡组代码暂不可用，请重试一次。")
            return

        post_id, entry, deck = chosen
        self._record_random_pick(session_key, post_id)

        content, build_error = await self._build_random_deck_content(entry, deck)
        if build_error or content is None:
            yield event.plain_result(build_error or "卡组图片生成失败，请稍后再试。")
            return

        yield event.chain_result(content)

    async def _scheduler_loop(self):
        fired_slots: Set[Tuple[date, str]] = set()
        start_now = self._now()
        if start_now.second > 0 or start_now.microsecond > 0:
            fired_slots.add(
                (start_now.date(), f"{start_now.hour:02d}:{start_now.minute:02d}")
            )

        while not self._terminated and self._should_run_scheduler():
            now = self._now()
            fired_slots = {slot for slot in fired_slots if slot[0] >= now.date()}
            upcoming = next_scheduled_run(self.settings.schedule_times, now, fired_slots)
            if upcoming is None:
                break
            target_dt, slot_key = upcoming
            while not self._terminated:
                now = self._now()
                remaining = (target_dt - now).total_seconds()
                if remaining <= 0:
                    break
                await asyncio.sleep(min(remaining, SCHEDULE_MAX_SLEEP_SECONDS))
            if self._terminated:
                break
            fired_slots.add(slot_key)
            try:
                await self._run_scheduled_push(slot_key[1])
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(f"{PLUGIN_NAME}定时随机卡组任务执行失败（{slot_key[1]}）：{exc}")

    async def _run_scheduled_push(self, slot: str):
        if not self.settings.schedule_enabled or not self.settings.schedule_groups:
            return

        target_umos = resolve_group_umos(
            self.settings.schedule_groups,
            self.settings.schedule_platform_id,
            self._active_platforms(),
        )
        if not target_umos:
            logger.warning(
                f"{PLUGIN_NAME}定时随机卡组（{slot}）未找到可用的目标平台适配器，已跳过。"
            )
            return

        query, error = parse_random_deck_args(
            self.settings.schedule_filter_args.split(),
            self.settings.random_default_mode,
            RANDOM_DAYS[self.settings.random_default_period],
        )
        if error or query is None:
            first_line = (error or "").splitlines()[0] if error else "参数无效"
            logger.warning(
                f"{PLUGIN_NAME}定时随机卡组（{slot}）筛选条件无效，已跳过：{first_line}"
            )
            return

        try:
            candidates = await self.data.random_deck_candidates(query)
        except SourceError as exc:
            logger.warning(f"{PLUGIN_NAME}定时随机卡组（{slot}）列表查询失败：{exc}")
            return

        if not candidates:
            logger.warning(
                f"{PLUGIN_NAME}定时随机卡组（{slot}）没有找到{describe_query(query)}，已跳过。"
            )
            return

        batch_used_ids: Set[int] = set()
        for index, umo in enumerate(target_umos):
            if self._terminated:
                return
            chosen, _ = await self._pick_random_deck(
                candidates, umo, exclude_ids=batch_used_ids
            )
            if chosen is None:
                logger.warning(
                    f"{PLUGIN_NAME}定时随机卡组（{slot}）为群聊 {umo} 抽取可用卡组失败，已跳过。"
                )
                continue

            post_id, entry, deck = chosen
            content, build_error = await self._build_random_deck_content(
                entry, deck, prefix=self.settings.schedule_message_prefix
            )
            if build_error or content is None:
                logger.warning(
                    f"{PLUGIN_NAME}定时随机卡组（{slot}）生成群聊 {umo} 消息失败：{build_error}"
                )
                continue

            try:
                await self.context.send_message(umo, MessageChain(content))
            except Exception as exc:
                logger.warning(
                    f"{PLUGIN_NAME}定时随机卡组（{slot}）向群聊 {umo} 发送失败：{exc}"
                )
            else:
                batch_used_ids.add(post_id)
                self._record_random_pick(umo, post_id)

            if index + 1 < len(target_umos) and not self._terminated:
                low, high = self._schedule_send_delay
                delay = random.uniform(low, high) if high > low else low
                if delay > 0:
                    await asyncio.sleep(delay)

    def _guess_session_identity(
        self, event: AstrMessageEvent
    ) -> Tuple[Tuple[str, str, str], str, str, str, str]:
        get_pid = getattr(event, "get_platform_id", None)
        get_pname = getattr(event, "get_platform_name", None)
        platform_id = (
            str(get_pid() or "").strip() if callable(get_pid) else ""
        ) or (
            str(get_pname() or "").strip() if callable(get_pname) else ""
        ) or "default"
        get_gid = getattr(event, "get_group_id", None)
        group_id = str(get_gid() or "").strip() if callable(get_gid) else ""
        get_sid = getattr(event, "get_sender_id", None)
        sender_id = str(get_sid() or "").strip() if callable(get_sid) else ""
        get_sname = getattr(event, "get_sender_name", None)
        sender_name = (
            str(get_sname() or "").strip() if callable(get_sname) else ""
        ) or sender_id or "匿名玩家"
        raw_umo = str(getattr(event, "unified_msg_origin", "") or "").strip()

        if group_id:
            session_key = (platform_id, "group", group_id)
            if raw_umo and ":GroupMessage:" in raw_umo and raw_umo.endswith(f":{group_id}"):
                reply_umo = raw_umo
            elif platform_id and platform_id != "default":
                reply_umo = f"{platform_id}:GroupMessage:{group_id}"
            else:
                reply_umo = raw_umo or f"{platform_id}:GroupMessage:{group_id}"
        else:
            session_key = (platform_id, "private", sender_id or raw_umo or "solo")
            reply_umo = raw_umo

        return session_key, reply_umo, group_id, sender_id, sender_name

    def _is_admin_event(self, event: AstrMessageEvent, sender_id: str) -> bool:
        if getattr(event, "role", "") == "admin":
            return True
        is_admin = getattr(event, "is_admin", None)
        if callable(is_admin):
            try:
                if is_admin():
                    return True
            except Exception:
                pass
        cfg = getattr(self.context, "astrbot_config", None)
        if isinstance(cfg, dict):
            admins = cfg.get("admins_id") or ()
            if sender_id and sender_id in {str(x) for x in admins}:
                return True
        return False

    def _record_recent_guess_card(
        self, session_key: Tuple[str, str, str], card_id: str
    ):
        recent = self._recent_guess_cards.get(session_key)
        if recent is None:
            recent = deque(maxlen=RECENT_GUESS_PER_SESSION)
            self._recent_guess_cards[session_key] = recent
        recent.append(card_id)
        self._recent_guess_cards.move_to_end(session_key)
        while len(self._recent_guess_cards) > RECENT_PICKS_MAX_SESSIONS:
            self._recent_guess_cards.popitem(last=False)

    async def _get_guess_index(
        self, *, include_english: bool = False
    ) -> GuessCatalogIndex:
        zh_catalog = await self.data.catalog("zhCN")
        en_catalog: Optional[Dict[int, Card]] = None
        if include_english:
            try:
                en_catalog = await self.data.catalog("enUS")
            except SourceError as exc:
                logger.warning(f"炉石猜卡英文目录加载失败，继续使用中文匹配：{exc}")
        else:
            cached_en = self.data._catalogs.get("enUS")
            if cached_en:
                en_catalog = cached_en[1]

        cache_sig = (id(zh_catalog), id(en_catalog) if en_catalog is not None else 0)
        if (
            self._guess_index_cache is not None
            and self._guess_index_cache[0] == cache_sig[0]
            and self._guess_index_cache[1] == cache_sig[1]
        ):
            return self._guess_index_cache[2]

        index = await run_in_thread(build_guess_catalog_index, zh_catalog, en_catalog)
        self._guess_index_cache = (cache_sig[0], cache_sig[1], index)
        return index

    @staticmethod
    def _cancel_session_tasks(session: GuessSession):
        current = asyncio.current_task()
        for attr in ("timeout_task", "riddle_task"):
            task = getattr(session, attr, None)
            setattr(session, attr, None)
            if task is not None and task is not current and not task.done():
                task.cancel()

    def _finish_guess_session(self, session: GuessSession):
        session.finished = True
        if self._guess_sessions.get(session.session_key) is session:
            self._guess_sessions.pop(session.session_key, None)
        self._cancel_session_tasks(session)

    async def _pregenerate_llm_riddle(self, session: GuessSession):
        if not self.settings.guess_use_llm_riddle or self._terminated:
            return
        get_pid = getattr(self.context, "get_current_chat_provider_id", None)
        llm_gen = getattr(self.context, "llm_generate", None)
        if not callable(get_pid) or not callable(llm_gen):
            return
        try:
            provider_id = await get_pid(umo=session.reply_umo)
            if not provider_id or session.finished or self._terminated:
                return
            sys_prompt, user_prompt = build_llm_riddle_prompts(
                session.card, session.in_standard
            )
            resp = await asyncio.wait_for(
                llm_gen(
                    chat_provider_id=provider_id,
                    prompt=user_prompt,
                    system_prompt=sys_prompt,
                ),
                timeout=GUESS_LLM_TIMEOUT_SECONDS,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(f"{PLUGIN_NAME}猜卡抽象谜面生成失败，将使用本地规则回退：{exc}")
            return

        if session.finished or self._terminated:
            return
        raw = extract_llm_text(resp)
        riddle = sanitize_llm_riddle(raw, session.card, session.english_name)
        if riddle:
            session.llm_riddle = riddle
        elif raw:
            logger.info(f"{PLUGIN_NAME}猜卡大模型谜面未通过防泄露校验，将使用本地规则回退。")

    async def _reveal_card_content(self, card: Card, summary_text: str) -> list:
        content: list = [Plain(summary_text)]
        try:
            full_img = await self.data.card_image(card.id, resolution=512)
        except SourceError as exc:
            logger.warning(f"炉石猜卡揭晓完整卡图失败（{card.id}）：{exc}")
            full_img = None
        if full_img is not None:
            content.append(Image.fromBytes(full_img))
            del full_img
        return content

    async def _guess_timeout_watcher(self, session: GuessSession):
        try:
            await asyncio.sleep(self.settings.guess_timeout_seconds)
        except asyncio.CancelledError:
            return
        async with session.lock:
            if session.finished or self._terminated:
                return
            self._finish_guess_session(session)
            summary = (
                f"时间到！本局无人猜中。\n"
                f"正确答案：【{session.card.name}】\n"
                f"{build_clue_1(session.card, session.in_standard)}"
            )
            content = await self._reveal_card_content(session.card, summary)
            if session.reply_umo:
                try:
                    await self.context.send_message(
                        session.reply_umo, MessageChain(content)
                    )
                except Exception as exc:
                    logger.warning(f"{PLUGIN_NAME}猜卡超时揭晓发送失败：{exc}")

    async def _advance_guess_stage(
        self, session: GuessSession, *, reason: str
    ) -> list:
        session.wrong_since_hint = 0
        if session.stage == 0:
            session.stage = 1
            clue = build_clue_1(session.card, session.in_standard)
            text = (
                f"{reason}，解锁线索 1/3（当前答对可得 {POINTS_BY_STAGE[1]} 分）：\n"
                f"{clue}"
            )
            content: list = [Plain(text)]
            try:
                pic = await run_in_thread(
                    render_distorted_artwork,
                    session.artwork_bytes,
                    session.visual_mode,
                    1,
                    session.focus,
                    self.settings.font_file,
                )
                content.append(Image.fromBytes(pic))
                del pic
            except (OSError, ValueError) as exc:
                logger.warning(f"炉石猜卡 1 级残图渲染失败：{exc}")
            return content

        if session.stage == 1:
            session.stage = 2
            riddle_task = session.riddle_task
            if (
                session.llm_riddle is None
                and riddle_task is not None
                and not riddle_task.done()
            ):
                try:
                    await asyncio.wait_for(
                        asyncio.shield(riddle_task), timeout=GUESS_LLM_WAIT_SECONDS
                    )
                except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                    pass
            clue = build_clue_2(session.card, session.llm_riddle)
            text = (
                f"{reason}，解锁线索 2/3（当前答对可得 {POINTS_BY_STAGE[2]} 分）：\n"
                f"{clue}"
            )
            return [Plain(text)]

        if session.stage == 2:
            session.stage = 3
            clue = build_clue_3(session.card)
            text = (
                f"{reason}，解锁线索 3/3（当前答对可得 {POINTS_BY_STAGE[3]} 分）：\n"
                f"{clue}"
            )
            content = [Plain(text)]
            try:
                pic = await run_in_thread(
                    render_distorted_artwork,
                    session.artwork_bytes,
                    session.visual_mode,
                    2,
                    session.focus,
                    self.settings.font_file,
                )
                content.append(Image.fromBytes(pic))
                del pic
            except (OSError, ValueError) as exc:
                logger.warning(f"炉石猜卡 3 级残图渲染失败：{exc}")
            return content

        # Stage 3 exhausted -> reveal answer and end round.
        self._finish_guess_session(session)
        summary = (
            f"全部线索已用尽，本局无人猜中！\n"
            f"正确答案：【{session.card.name}】\n"
            f"{build_clue_1(session.card, session.in_standard)}"
        )
        return await self._reveal_card_content(session.card, summary)

    @filter.command("猜卡", alias={"炉石猜卡"})
    async def start_guess_card(self, event: AstrMessageEvent):
        """开启一局炉石卡牌残图 & 线索猜猜乐。"""
        if not self.settings.guess_enabled:
            yield event.plain_result("残图猜卡功能已在插件配置中关闭。")
            return

        options, error = parse_guess_start_args(
            command_body(event).split(), self.settings.guess_default_pool
        )
        if error or options is None:
            yield event.plain_result(error or self._guess_usage)
            return

        session_key, reply_umo, group_id, sender_id, sender_name = (
            self._guess_session_identity(event)
        )
        active = self._guess_sessions.get(session_key)
        if active is not None and not active.finished:
            yield event.plain_result(
                "当前已有正在进行的猜卡对局，直接发卡名即可抢答；需要提示请发 /猜卡提示，放弃请发 /不猜了。"
            )
            return

        try:
            index = await self._get_guess_index()
        except SourceError as exc:
            logger.warning(f"炉石猜卡目录加载失败：{exc}")
            yield event.plain_result("暂时无法读取炉石卡牌资料，请稍后再试。")
            return

        pool = select_guess_pool(index, options.pool)
        if not pool:
            yield event.plain_result(f"卡池「{options.pool}」暂无可用卡牌，请换个卡池重试。")
            return

        recent = self._recent_guess_cards.get(session_key)
        fresh = [c for c in pool if not recent or c.id not in recent]
        stale = [c for c in pool if recent and c.id in recent]
        random.shuffle(fresh)
        random.shuffle(stale)
        ordered = fresh + stale

        chosen_card: Optional[Card] = None
        artwork_bytes: Optional[bytes] = None
        for candidate in ordered[:GUESS_ART_MAX_ATTEMPTS]:
            try:
                art = await self.data.card_artwork(candidate.id, resolution=512)
            except SourceError as exc:
                logger.warning(f"炉石猜卡原画拉取失败（{candidate.id}）：{exc}")
                continue
            if art is not None:
                chosen_card = candidate
                artwork_bytes = art
                break

        if chosen_card is None or artwork_bytes is None:
            yield event.plain_result("暂时无法获取卡牌原画，请稍后再试。")
            return

        visual_mode = options.visual_mode or random.choice(VISUAL_MODES)
        focus = (round(random.uniform(0.32, 0.68), 3), round(random.uniform(0.28, 0.66), 3))
        try:
            picture = await run_in_thread(
                render_distorted_artwork,
                artwork_bytes,
                visual_mode,
                0,
                focus,
                self.settings.font_file,
            )
        except (OSError, ValueError) as exc:
            logger.warning(f"炉石猜卡首图渲染失败（{chosen_card.id}）：{exc}")
            yield event.plain_result("残图生成失败，请重试一次。")
            return

        # Guard against concurrent /猜卡 commands racing while fetching art.
        if session_key in self._guess_sessions and not self._guess_sessions[session_key].finished:
            yield event.plain_result("当前已有正在进行的猜卡对局，请直接抢答！")
            return

        card_key = name_key(chosen_card.name)
        session = GuessSession(
            session_key=session_key,
            reply_umo=reply_umo,
            group_id=group_id,
            starter_id=sender_id,
            starter_name=sender_name,
            card=chosen_card,
            in_standard=card_key in index.standard_keys,
            english_name=index.dbf_to_en_name.get(chosen_card.dbf_id, ""),
            pool_mode=options.pool,
            visual_mode=visual_mode,
            focus=focus,
            artwork_bytes=artwork_bytes,
            started_at=monotonic(),
        )
        self._guess_sessions[session_key] = session
        self._record_recent_guess_card(session_key, chosen_card.id)
        session.timeout_task = asyncio.create_task(self._guess_timeout_watcher(session))
        if self.settings.guess_use_llm_riddle:
            session.riddle_task = asyncio.create_task(
                self._pregenerate_llm_riddle(session)
            )

        mode_label = VISUAL_MODE_NAMES.get(visual_mode, visual_mode)
        scope_hint = "" if group_id else "（私聊练习模式，不计入群排行）\n"
        intro = (
            f"炉石残图猜猜乐开始！（卡池：{options.pool} · 模式：{mode_label}）\n"
            f"{scope_hint}"
            f"直接发送卡牌名称即可抢答！当前 0 线索秒杀可得 {POINTS_BY_STAGE[0]} 分。\n"
            f"每错 {self.settings.guess_wrong_per_hint} 次自动解锁新线索或更清晰残图，"
            f"也可发 /猜卡提示 或 /不猜了（{self.settings.guess_timeout_seconds} 秒后自动揭晓）。"
        )
        yield event.chain_result([Plain(intro), Image.fromBytes(picture)])
        del picture

    @filter.command("猜卡提示", alias={"炉石提示"})
    async def guess_card_hint(self, event: AstrMessageEvent):
        """手动解锁当前猜卡对局的下一级线索。"""
        session_key, _, _, _, _ = self._guess_session_identity(event)
        session = self._guess_sessions.get(session_key)
        if session is None or session.finished:
            yield event.plain_result("当前没有正在进行的猜卡对局，发送 /猜卡 即可开局。")
            return
        async with session.lock:
            if session.finished:
                return
            if session.stage >= 3:
                yield event.plain_result(
                    "全部 3 级线索已解锁完毕，直接发卡名抢答或发 /不猜了 公布答案。"
                )
                return
            content = await self._advance_guess_stage(session, reason="已手动请求提示")
            yield event.chain_result(content)

    @filter.command("不猜了", alias={"跳过猜卡", "炉石跳过"})
    async def skip_guess_card(self, event: AstrMessageEvent):
        """放弃当前猜卡对局并公布高清完整卡片与答案。"""
        session_key, _, _, sender_id, sender_name = self._guess_session_identity(event)
        session = self._guess_sessions.get(session_key)
        if session is None or session.finished:
            yield event.plain_result("当前没有正在进行的猜卡对局。")
            return
        async with session.lock:
            if session.finished:
                return
            elapsed = monotonic() - session.started_at
            if (
                elapsed < GUESS_SKIP_PROTECT_SECONDS
                and sender_id != session.starter_id
                and not self._is_admin_event(event, sender_id)
            ):
                remain = max(1, int(GUESS_SKIP_PROTECT_SECONDS - elapsed + 0.99))
                yield event.plain_result(
                    f"开局未满 {int(GUESS_SKIP_PROTECT_SECONDS)} 秒，仅开局者或管理员可跳过（还剩 {remain} 秒）。"
                )
                return
            self._finish_guess_session(session)
            summary = (
                f"{sender_name} 结束了本局猜卡。\n"
                f"正确答案：【{session.card.name}】\n"
                f"{build_clue_1(session.card, session.in_standard)}"
            )
            content = await self._reveal_card_content(session.card, summary)
            yield event.chain_result(content)

    @filter.command("猜卡榜", alias={"炉石猜卡榜"})
    async def guess_card_leaderboard(self, event: AstrMessageEvent):
        """查看本群炉石残图猜卡 Top 10 排行榜。"""
        _, _, group_id, _, _ = self._guess_session_identity(event)
        if not group_id:
            yield event.plain_result("猜卡排行榜按群聊独立统计，请在群聊中使用 /猜卡榜。")
            return

        top = await self._guess_store.top_players(group_id, limit=10)
        if not top:
            yield event.plain_result("本群还没有猜卡战绩，发送 /猜卡 来开启第一局吧！")
            return

        rows = [
            (idx, stat.name, stat.score, stat.correct, stat.snipes, stat.best_streak)
            for idx, stat in enumerate(top, start=1)
        ]
        try:
            picture = await run_in_thread(
                render_guess_leaderboard,
                f"群号 {group_id}",
                rows,
                self.settings.font_file,
            )
        except (FontUnavailable, OSError) as exc:
            logger.warning(f"炉石猜卡排行榜出图失败，降级为文本发送：{exc}")
            lines = ["炉石猜卡群排行榜（Top 10）"]
            for rank, name, score, correct, snipes, streak in rows:
                lines.append(
                    f"{rank}. {name} — {score} 分（答对 {correct} · 秒杀 {snipes} · 最高连胜 {streak}）"
                )
            yield event.plain_result("\n".join(lines))
            return

        yield event.chain_result([Image.fromBytes(picture)])
        del picture

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_guess_message(self, event: AstrMessageEvent):
        if not self._guess_sessions and not self._tf_sessions:
            return
        session_key, _, group_id, sender_id, sender_name = (
            self._guess_session_identity(event)
        )
        raw_text = (event.get_message_str() or "").strip()
        if not raw_text or raw_text[0] in ("/", "!", "！", "\\"):
            return

        # 1. Handle active True/False card betting votes first.
        tf_session = self._tf_sessions.get(session_key)
        if tf_session is not None and not tf_session.finished:
            vote = parse_tf_vote(raw_text)
            if vote is not None:
                async with tf_session.lock:
                    if not tf_session.finished:
                        tf_session.votes[sender_id or sender_name] = (sender_name, vote)
                        event.stop_event()
                return

        # 2. Handle active distorted-art card guess round.
        session = self._guess_sessions.get(session_key)
        if session is None or session.finished:
            return

        need_english = bool(_ASCII_LETTER_RE.search(raw_text))
        try:
            index = await self._get_guess_index(include_english=need_english)
        except SourceError:
            return

        async with session.lock:
            if session.finished:
                return
            if not session.english_name and need_english:
                session.english_name = index.dbf_to_en_name.get(
                    session.card.dbf_id, ""
                )

            if is_correct_guess(
                raw_text, session.card, session.english_name, index.unique_prefixes
            ):
                self._finish_guess_session(session)
                event.stop_event()
                stage = min(session.stage, len(POINTS_BY_STAGE) - 1)
                points = POINTS_BY_STAGE[stage]
                is_snipe = session.stage == 0
                elapsed = max(1, int(monotonic() - session.started_at))

                if group_id:
                    stat = await self._guess_store.record_win(
                        group_id, sender_id or sender_name, sender_name, points, is_snipe
                    )
                    snipe_badge = " ⚡零线索秒杀！" if is_snipe else ""
                    streak_text = (
                        f" · 当前 {stat.current_streak} 连胜"
                        if stat.current_streak >= 2
                        else ""
                    )
                    score_line = (
                        f"本局得分：+{points} 分{snipe_badge}\n"
                        f"群内战绩：总分 {stat.score} 分 · 答对 {stat.correct} 次"
                        f"{streak_text}（用时 {elapsed} 秒）"
                    )
                else:
                    snipe_badge = " ⚡零线索秒杀！" if is_snipe else ""
                    score_line = (
                        f"答对用时 {elapsed} 秒{snipe_badge}（私聊练习模式不计群榜）"
                    )

                summary = (
                    f"恭喜 {sender_name} 抢答正确！\n"
                    f"正确答案：【{session.card.name}】\n"
                    f"{score_line}"
                )
                content = await self._reveal_card_content(session.card, summary)
                yield event.chain_result(content)
                return

            if not is_valid_guess_attempt(raw_text, index):
                return

            session.wrong_count += 1
            session.wrong_since_hint += 1
            step = self.settings.guess_wrong_per_hint
            if session.wrong_since_hint < step:
                return

            event.stop_event()
            content = await self._advance_guess_stage(
                session, reason=f"已累计猜错 {session.wrong_count} 次"
            )
            yield event.chain_result(content)

    # ---- v2.0.0: Cooldown, @ extraction, Pack, Yogg, DIY, True/False, Deck Roast ----

    def _check_cooldown(
        self, feature: str, scope_key: str, seconds: int
    ) -> Optional[int]:
        if seconds <= 0:
            return None
        now = monotonic()
        if len(self._cooldowns) > 512:
            self._cooldowns = {k: v for k, v in self._cooldowns.items() if v > now}
        key = (feature, scope_key)
        until = self._cooldowns.get(key, 0.0)
        if until > now:
            return max(1, int(until - now + 0.99))
        self._cooldowns[key] = now + seconds
        return None

    def _extract_at_target(self, event: AstrMessageEvent) -> Tuple[str, str]:
        """Extract first non-bot @mention (qq, display_name) from AstrBot message chain."""
        self_id = str(
            (event.get_self_id() if callable(getattr(event, "get_self_id", None)) else "")
            or ""
        ).strip()
        msg_obj = getattr(event, "message_obj", None)
        chain = getattr(msg_obj, "message", None)
        if isinstance(chain, list):
            for comp in chain:
                if type(comp).__name__ == "At" or hasattr(comp, "qq"):
                    qq = str(getattr(comp, "qq", "") or "").strip()
                    if not qq or qq == self_id or qq.casefold() == "all":
                        continue
                    name = str(getattr(comp, "name", "") or "").strip().lstrip("@")
                    return qq, (name or f"群友{qq[-4:]}")
        return "", ""

    @staticmethod
    def _strip_at_tokens(body: str, target_qq: str, target_name: str) -> str:
        text = body.strip()
        if target_qq:
            text = re.sub(rf"@\s*{re.escape(target_qq)}\b", "", text)
        if target_name:
            text = re.sub(rf"@\s*{re.escape(target_name)}", "", text)
        text = re.sub(r"\[CQ:at,[^\]]+\]", "", text)
        return " ".join(text.split())

    async def _random_class_artwork(
        self, catalog: Dict[int, Card], card_class: str
    ) -> Optional[bytes]:
        candidates = [
            c
            for c in catalog.values()
            if c.collectible
            and c.card_type in {"MINION", "SPELL", "WEAPON", "LOCATION", "HERO"}
            and c.card_class == card_class
        ]
        if not candidates:
            candidates = [
                c
                for c in catalog.values()
                if c.collectible and c.card_type == "MINION"
            ]
        random.shuffle(candidates)
        for card in candidates[:5]:
            try:
                art = await self.data.card_artwork(card.id, resolution=512)
            except SourceError:
                continue
            if art is not None:
                return art
        return None

    async def _run_open_packs(self, event: AstrMessageEvent, count: int):
        if not self.settings.pack_enabled:
            yield event.plain_result("模拟开包功能已在插件配置中关闭。")
            return
        _, _, _, sender_id, sender_name = self._guess_session_identity(event)
        user_key = sender_id or sender_name

        try:
            catalog = await self.data.catalog("zhCN")
        except SourceError as exc:
            logger.warning(f"模拟开包加载卡牌目录失败：{exc}")
            yield event.plain_result("暂时无法读取炉石卡牌资料，请稍后再试。")
            return

        pools = await run_in_thread(build_packable_pools, catalog)
        selection, error = resolve_pack_selection(command_body(event).split(), pools)
        if error or selection is None:
            yield event.plain_result(error or "开包参数无效。")
            return

        wait = self._check_cooldown("pack", user_key, self.settings.pack_cooldown_seconds)
        if wait is not None:
            yield event.plain_result(f"开包手速太快啦，请 {wait} 秒后再抽。")
            return

        set_code, set_name, is_golden = selection
        pity_key = f"GOLD:{set_code}" if is_golden else set_code
        pity = await self._pack_store.get_pity(user_key, pity_key)
        batch = open_packs(
            set_code=set_code,
            set_name=set_name,
            pool=pools[set_code],
            pity=pity,
            count=count,
            is_golden_pack=is_golden,
        )
        best_pack = max(p.dust for p in batch.packs)
        await self._pack_store.update_after_open(
            user_id=user_key,
            display_name=sender_name,
            pity_key=pity_key,
            new_pity=batch.new_pity,
            packs_opened=len(batch.packs),
            total_dust=batch.total_dust,
            legendaries=batch.legendaries,
            golden_legendaries=batch.golden_legendaries,
            signatures=batch.signatures,
            epics=batch.epics,
            best_pack_dust=best_pack,
        )

        # Fetch unique card renders concurrently (256px is crisp and fast for 5/25 card layouts).
        unique_ids = sorted({c.card.id for p in batch.packs for c in p.cards})

        async def _get_png(cid: str) -> Tuple[str, Optional[bytes]]:
            try:
                return cid, await self.data.card_image(cid, resolution=256)
            except SourceError:
                return cid, None

        fetched = await asyncio.gather(*(_get_png(cid) for cid in unique_ids))
        card_images = {cid: data for cid, data in fetched if data}

        renderer = render_single_pack if len(batch.packs) == 1 else render_five_packs
        try:
            picture = await run_in_thread(
                renderer, sender_name, batch, card_images, self.settings.font_file
            )
        except (FontUnavailable, OSError) as exc:
            logger.warning(f"模拟开包出图失败，降级为文本：{exc}")
            lines = [
                f"{sender_name} 开启《{batch.set_name}》{'金包' if is_golden else '卡包'} ×{len(batch.packs)}（共 {batch.total_dust} 尘）"
            ]
            for idx, pack in enumerate(batch.packs, start=1):
                names = "、".join(
                    f"{'★' if c.rarity == 'LEGENDARY' else ''}{'异画' if c.is_signature else '金' if c.is_golden else ''}{c.card.name}"
                    for c in pack.cards
                )
                lines.append(f"#{idx}（{pack.dust}尘）：{names}")
            lines.append(f"欧非鉴定：{batch.verdict}\n{batch.pity_hint}")
            yield event.plain_result("\n".join(lines))
            return

        yield event.chain_result([Image.fromBytes(picture)])
        del picture, card_images

    @filter.command("开包", alias={"炉石开包"})
    async def open_one_pack(self, event: AstrMessageEvent):
        """模拟开启 1 包炉石卡牌并生成炫光开包图。"""
        async for reply in self._run_open_packs(event, 1):
            yield reply

    @filter.command("五连抽", alias={"炉石五连抽"})
    async def open_five_packs(self, event: AstrMessageEvent):
        """模拟五连开包并拼接单张 5×5 总览结算图。"""
        async for reply in self._run_open_packs(event, 5):
            yield reply

    @filter.command("欧非鉴定", alias={"开包记录"})
    async def pack_luck_report(self, event: AstrMessageEvent):
        """查看个人累计开包统计、出橙率与保底进度。"""
        if not self.settings.pack_enabled:
            yield event.plain_result("模拟开包功能已在插件配置中关闭。")
            return
        _, _, _, sender_id, sender_name = self._guess_session_identity(event)
        profile = await self._pack_store.get_profile(sender_id or sender_name)
        yield event.plain_result(format_luck_report(profile, sender_name))

    @filter.command("下傻龙", alias={"尤格萨隆", "傻龙电影院"})
    async def yogg_solo(self, event: AstrMessageEvent):
        """尤格萨隆单人施法电影院，随机连放真实炉石法术并生成结算长图。"""
        if not self.settings.yogg_enabled:
            yield event.plain_result("尤格萨隆电影院功能已在插件配置中关闭。")
            return
        body = command_body(event)
        spell_count = self.settings.yogg_default_spells
        if body:
            tok = body.split()[0]
            if not (tok.isascii() and tok.isdecimal()):
                yield event.plain_result("用法：/下傻龙 [法术数 1~20]，例如 /下傻龙 12")
                return
            spell_count = int(tok)
            if not 1 <= spell_count <= 20:
                yield event.plain_result("单场电影法术数请设在 1 到 20 之间。")
                return

        session_key, _, _, _, sender_name = self._guess_session_identity(event)
        wait = self._check_cooldown(
            "yogg", str(session_key), self.settings.yogg_cooldown_seconds
        )
        if wait is not None:
            yield event.plain_result(f"古神刚演完一场正在歇息，请 {wait} 秒后再赞美尤格萨隆。")
            return

        try:
            catalog = await self.data.catalog("zhCN")
        except SourceError as exc:
            logger.warning(f"傻龙电影院加载目录失败：{exc}")
            yield event.plain_result("暂时无法读取炉石法术池，请稍后再试。")
            return

        spells = await run_in_thread(collect_yogg_spells, catalog)
        if not spells:
            yield event.plain_result("法术池为空，暂时无法开演。")
            return

        report = simulate_yogg_solo(spells, spell_count, sender_name)
        spell_ids = {log.spell_id for log in report.logs if log.spell_id}

        async def _safe_yogg_art():
            try:
                return await self.data.card_artwork("OG_134", resolution=256)
            except SourceError:
                return None

        async def _safe_spell_tiles():
            if not spell_ids:
                return {}
            try:
                return await self.data.tiles(spell_ids)
            except SourceError:
                return {}

        yogg_art, spell_tiles = await asyncio.gather(_safe_yogg_art(), _safe_spell_tiles())

        try:
            picture = await run_in_thread(
                render_yogg_solo_report,
                report,
                yogg_art,
                self.settings.font_file,
                spell_tiles=spell_tiles,
            )
        except (FontUnavailable, OSError) as exc:
            logger.warning(f"傻龙电影院出图失败，降级为文本：{exc}")
            lines = [f"【尤格萨隆电影院 · {sender_name}】"]
            lines.extend(
                f"{log.actor} [{log.spell_cost}费]《{log.spell_name}》：{log.summary}"
                for log in report.logs
            )
            lines.append(f"{report.end_reason}\n总评：{report.verdict}")
            yield event.plain_result("\n".join(lines))
            return

        yield event.chain_result([Image.fromBytes(picture)])
        del picture

    @filter.command("傻龙决斗", alias={"尤格决斗"})
    async def yogg_duel(self, event: AstrMessageEvent):
        """群友 30 血即时傻龙 PVP 决斗。"""
        if not self.settings.yogg_enabled:
            yield event.plain_result("尤格萨隆决斗功能已在插件配置中关闭。")
            return
        session_key, _, _, sender_id, sender_name = self._guess_session_identity(event)
        target_qq, target_name = self._extract_at_target(event)
        body = self._strip_at_tokens(command_body(event), target_qq, target_name)
        if not target_qq and body:
            target_name = body.split()[0][:16]
        if not target_name:
            yield event.plain_result("用法：/傻龙决斗 @一位群友（也可填对手名字）")
            return
        if target_qq and sender_id and target_qq == sender_id:
            yield event.plain_result("不能跟自己决斗，请 @ 一位群友来场古神对轰！")
            return

        wait = self._check_cooldown(
            "yogg_duel", str(session_key), self.settings.yogg_cooldown_seconds
        )
        if wait is not None:
            yield event.plain_result(f"决斗场刚散场，请 {wait} 秒后再开一局。")
            return

        try:
            catalog = await self.data.catalog("zhCN")
        except SourceError as exc:
            logger.warning(f"傻龙决斗加载目录失败：{exc}")
            yield event.plain_result("暂时无法读取炉石法术池，请稍后再试。")
            return

        spells = await run_in_thread(collect_yogg_spells, catalog)
        if not spells:
            yield event.plain_result("法术池为空，暂时无法决斗。")
            return

        report = simulate_yogg_duel(spells, sender_name, target_name)
        spell_ids = {log.spell_id for log in report.logs if log.spell_id}

        async def _safe_duel_tiles():
            if not spell_ids:
                return {}
            try:
                return await self.data.tiles(spell_ids)
            except SourceError:
                return {}

        p1_av, p2_av, spell_tiles = await asyncio.gather(
            self.data.fetch_avatar(sender_id),
            self.data.fetch_avatar(target_qq),
            _safe_duel_tiles(),
        )
        try:
            picture = await run_in_thread(
                render_yogg_duel_report,
                report,
                p1_av,
                p2_av,
                self.settings.font_file,
                spell_tiles=spell_tiles,
            )
        except (FontUnavailable, OSError) as exc:
            logger.warning(f"傻龙决斗出图失败，降级为文本：{exc}")
            lines = [f"【傻龙决斗】{report.p1_name} ({report.p1_hp}血) VS {report.p2_name} ({report.p2_hp}血)"]
            lines.extend(
                f"#{log.step_no} {report.p1_name if log.actor == 'P1' else report.p2_name} 《{log.spell_name}》：{log.summary}"
                for log in report.logs[:12]
            )
            lines.append(f"总评：{report.verdict}")
            yield event.plain_result("\n".join(lines))
            return

        yield event.chain_result([Image.fromBytes(picture)])
        del picture

    @filter.command("造卡", alias={"群友造卡"})
    async def diy_make_card(self, event: AstrMessageEvent):
        """给群友或自己制作仿真炉石卡牌图。"""
        if not self.settings.diy_enabled:
            yield event.plain_result("DIY 造卡工坊功能已在插件配置中关闭。")
            return
        _, reply_umo, _, sender_id, sender_name = self._guess_session_identity(event)
        target_qq, target_name = self._extract_at_target(event)
        prompt = self._strip_at_tokens(command_body(event), target_qq, target_name)
        if not prompt:
            yield event.plain_result(
                "用法：/造卡 [@某群友] <群梗或创意>\n例如：/造卡 @张三 每次打牌必伏笔"
            )
            return

        wait = self._check_cooldown(
            "diy", sender_id or sender_name, self.settings.diy_cooldown_seconds
        )
        if wait is not None:
            yield event.plain_result(f"造卡工坊冷却中，请 {wait} 秒后再试。")
            return

        use_qq = target_qq or sender_id
        use_name = target_name or sender_name
        (spec, _), avatar = await asyncio.gather(
            generate_diy_card(self.context, reply_umo, use_name, prompt),
            self.data.fetch_avatar(use_qq),
        )
        artwork = avatar
        if artwork is None:
            try:
                catalog = await self.data.catalog("zhCN")
                artwork = await self._random_class_artwork(catalog, spec.card_class)
            except SourceError:
                artwork = None

        try:
            picture = await run_in_thread(
                render_diy_card,
                spec,
                artwork,
                header_badge="炉石 DIY 造卡工坊",
                font_file=self.settings.font_file,
            )
        except (FontUnavailable, OSError) as exc:
            logger.warning(f"DIY 造卡出图失败：{exc}")
            yield event.plain_result(
                f"【{spec.name}】{spec.cost}费 {spec.attack or ''}/{spec.health or ''}\n"
                f"{spec.text}\n「{spec.flavor}」"
            )
            return

        yield event.chain_result([Image.fromBytes(picture)])
        del picture

    @filter.command("评卡", alias={"打分卡", "DIY评卡"})
    async def diy_rate_card(self, event: AstrMessageEvent):
        """将口胡 DIY 卡牌渲染为仿真卡图并给出营地老哥 1~5 分毒舌评测。"""
        if not self.settings.diy_enabled:
            yield event.plain_result("DIY 造卡与评卡功能已在插件配置中关闭。")
            return
        _, reply_umo, _, sender_id, sender_name = self._guess_session_identity(event)
        target_qq, target_name = self._extract_at_target(event)
        desc = self._strip_at_tokens(command_body(event), target_qq, target_name)
        if not desc:
            yield event.plain_result(
                "用法：/评卡 <你的口胡 DIY 卡牌描述>\n例如：/评卡 3费 4/5 战士随从 战吼：抽两张牌"
            )
            return

        wait = self._check_cooldown(
            "diy_rate", sender_id or sender_name, self.settings.diy_cooldown_seconds
        )
        if wait is not None:
            yield event.plain_result(f"平衡设计师正在喝咖啡，请 {wait} 秒后再提交新卡。")
            return

        spec, review, _ = await generate_diy_review(self.context, reply_umo, desc)
        artwork = await self.data.fetch_avatar(target_qq) if target_qq else None
        if artwork is None:
            try:
                catalog = await self.data.catalog("zhCN")
                artwork = await self._random_class_artwork(catalog, spec.card_class)
            except SourceError:
                artwork = None

        try:
            picture = await run_in_thread(
                render_diy_card,
                spec,
                artwork,
                review=review,
                header_badge="1 分卡打脸评测",
                font_file=self.settings.font_file,
            )
        except (FontUnavailable, OSError) as exc:
            logger.warning(f"DIY 评卡出图失败：{exc}")
            yield event.plain_result(
                f"【{spec.name}】评分：{review.score}/5（{review.verdict_tag}）\n{review.comment}"
            )
            return

        yield event.chain_result([Image.fromBytes(picture)])
        del picture

    def _finish_tf_session(self, session: TrueFalseSession):
        session.finished = True
        if self._tf_sessions.get(session.session_key) is session:
            self._tf_sessions.pop(session.session_key, None)
        task, session.timeout_task = session.timeout_task, None
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()

    async def _settle_tf_session(self, session: TrueFalseSession) -> list:
        challenge = session.challenge
        verdict = "✅ 答案揭晓：这是一张【真卡】！" if challenge.is_real else "❌ 答案揭晓：这是一张【假卡】！"

        winners: List[str] = []
        losers: List[str] = []
        outcomes: List[Tuple[str, str, bool]] = []
        for uid, (uname, vote) in session.votes.items():
            ok = vote == challenge.is_real
            outcomes.append((uid, uname, ok))
            (winners if ok else losers).append(uname)

        if session.group_id and outcomes:
            await self._tf_store.record_round(session.group_id, outcomes)

        lines = [verdict, f"解析：{challenge.explanation}"]
        if not session.votes:
            lines.append("本局无人下注，大家都选择观望。")
        else:
            lines.append(
                f"🔥 火眼金睛（{len(winners)}）：{'、'.join(winners) if winners else '全军覆没'}"
            )
            lines.append(
                f"🤡 翻车老玩家（{len(losers)}）：{'、'.join(losers) if losers else '无人翻车'}"
            )
        return await self._reveal_card_content(challenge.source_card, "\n".join(lines))

    async def _tf_timeout_watcher(self, session: TrueFalseSession):
        try:
            await asyncio.sleep(self.settings.tf_vote_seconds)
        except asyncio.CancelledError:
            return
        async with session.lock:
            if session.finished or self._terminated:
                return
            self._finish_tf_session(session)
            content = await self._settle_tf_session(session)
            if session.reply_umo:
                try:
                    await self.context.send_message(
                        session.reply_umo, MessageChain(content)
                    )
                except Exception as exc:
                    logger.warning(f"{PLUGIN_NAME}真假炉石卡自动开奖发送失败：{exc}")

    @filter.command("真假卡", alias={"真假炉石卡", "辨真假"})
    async def start_true_false(self, event: AstrMessageEvent):
        """开启一局 25 秒限时「真假炉石卡」大挑战。"""
        if not self.settings.tf_enabled:
            yield event.plain_result("真假炉石卡功能已在插件配置中关闭。")
            return
        session_key, reply_umo, group_id, sender_id, sender_name = (
            self._guess_session_identity(event)
        )
        active = self._tf_sessions.get(session_key)
        if active is not None and not active.finished:
            yield event.plain_result("当前已有进行中的真假炉石卡挑战，直接发送「真」或「假」下注，或发 /开奖 提前揭晓！")
            return

        wait = self._check_cooldown(
            "true_false", str(session_key), self.settings.tf_cooldown_seconds
        )
        if wait is not None:
            yield event.plain_result(f"刚考完一题老玩家正在缓神，请 {wait} 秒后再开新题。")
            return

        try:
            catalog = await self.data.catalog("zhCN")
        except SourceError as exc:
            logger.warning(f"真假卡加载目录失败：{exc}")
            yield event.plain_result("暂时无法读取炉石卡牌资料，请稍后再试。")
            return

        pool = await run_in_thread(select_obscure_candidates, catalog)
        if not pool:
            yield event.plain_result("暂无可用冷门题库，请稍后再试。")
            return

        random.shuffle(pool)
        donor: Optional[Card] = None
        artwork: Optional[bytes] = None
        for cand in pool[:GUESS_ART_MAX_ATTEMPTS]:
            try:
                art = await self.data.card_artwork(cand.id, resolution=512)
            except SourceError:
                continue
            if art is not None:
                donor = cand
                artwork = art
                break

        if donor is None or artwork is None:
            yield event.plain_result("暂时无法获取卡牌原画，请稍后再试。")
            return

        is_real = random.random() < 0.5
        challenge = await generate_true_false_challenge(
            self.context, reply_umo, donor, is_real=is_real
        )
        try:
            picture = await run_in_thread(
                render_diy_card,
                challenge.display_spec,
                artwork,
                header_badge="真假炉石卡大挑战",
                show_flavor=False,
                font_file=self.settings.font_file,
            )
        except (FontUnavailable, OSError) as exc:
            logger.warning(f"真假炉石卡出图失败：{exc}")
            yield event.plain_result("真假卡渲染需要中文字体，请检查服务器字体配置。")
            return

        if session_key in self._tf_sessions and not self._tf_sessions[session_key].finished:
            yield event.plain_result("当前已有进行中的真假炉石卡挑战，请直接发送「真」或「假」下注！")
            return

        session = TrueFalseSession(
            session_key=session_key,
            reply_umo=reply_umo,
            group_id=group_id,
            starter_id=sender_id,
            starter_name=sender_name,
            challenge=challenge,
            started_at=monotonic(),
        )
        self._tf_sessions[session_key] = session
        session.timeout_task = asyncio.create_task(self._tf_timeout_watcher(session))

        intro = (
            f"【真假炉石卡大挑战】老玩家自信鉴定开始！\n"
            f"请在 {self.settings.tf_vote_seconds} 秒内直接发送「真」或「假」下注（可改票，超时自动开奖，也可发 /开奖 提前揭晓）！"
        )
        yield event.chain_result([Plain(intro), Image.fromBytes(picture)])
        del picture

    @filter.command("开奖", alias={"揭晓真假"})
    async def settle_true_false_now(self, event: AstrMessageEvent):
        """提前揭晓当前真假炉石卡挑战结果。"""
        session_key, _, _, sender_id, _ = self._guess_session_identity(event)
        session = self._tf_sessions.get(session_key)
        if session is None or session.finished:
            yield event.plain_result("当前没有进行中的真假炉石卡挑战，发送 /真假卡 开始一局。")
            return
        async with session.lock:
            if session.finished:
                return
            elapsed = monotonic() - session.started_at
            if (
                elapsed < 8.0
                and sender_id != session.starter_id
                and not self._is_admin_event(event, sender_id)
            ):
                yield event.plain_result("刚开题不到 8 秒，给群友留点看卡时间吧（开局者或管理员可立即开奖）。")
                return
            self._finish_tf_session(session)
            content = await self._settle_tf_session(session)
            yield event.chain_result(content)

    @filter.command("锐评卡组", alias={"炉石锐评"})
    async def roast_deck_cmd(self, event: AstrMessageEvent):
        """精确解析卡组造价/曲线/针对卡并由大模型毒舌锐评，随附卡组图。"""
        if not self.settings.roast_enabled:
            yield event.plain_result("卡组毒舌锐评功能已在插件配置中关闭。")
            return
        body = command_body(event)
        if not body:
            yield event.plain_result("用法：/锐评卡组 <卡组代码>")
            return

        try:
            deck = decode_deck(body)
        except InvalidDeck:
            yield event.plain_result("无法识别卡组代码，请从游戏里重新复制后发送。")
            return

        _, reply_umo, _, sender_id, sender_name = self._guess_session_identity(event)
        wait = self._check_cooldown(
            "roast", sender_id or sender_name, self.settings.roast_cooldown_seconds
        )
        if wait is not None:
            yield event.plain_result(f"嘴炮充能中，请 {wait} 秒后再发卡组来挨骂。")
            return

        try:
            catalog, tiles = await self._deck_art([deck])
        except SourceError as exc:
            logger.warning(f"卡组锐评读取资料失败：{exc}")
            yield event.plain_result("暂时无法读取炉石卡牌资料，请稍后再试。")
            return

        audit = audit_deck(deck, catalog)
        roast_task = asyncio.create_task(
            generate_deck_roast(self.context, reply_umo, audit)
        )
        picture: Optional[bytes] = None
        try:
            picture = await run_in_thread(
                render_deck, deck, catalog, tiles, self.settings.font_file
            )
        except (FontUnavailable, OSError) as exc:
            logger.warning(f"卡组锐评附图渲染失败，仅发送文字锐评：{exc}")
        finally:
            del catalog, tiles

        roast_text, _ = await roast_task
        message = format_deck_roast_message(audit, roast_text)
        content: list = [Plain(message)]
        if picture is not None:
            content.append(Image.fromBytes(picture))
            del picture
        yield event.chain_result(content)

    async def terminate(self):
        self._terminated = True
        task, self._scheduler_task = self._scheduler_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        bg_tasks = []
        current = asyncio.current_task()
        for session in tuple(self._guess_sessions.values()):
            session.finished = True
            for attr in ("timeout_task", "riddle_task"):
                t = getattr(session, attr, None)
                setattr(session, attr, None)
                if t is not None and t is not current:
                    t.cancel()
                    bg_tasks.append(t)
        for tf_session in tuple(self._tf_sessions.values()):
            tf_session.finished = True
            t = tf_session.timeout_task
            tf_session.timeout_task = None
            if t is not None and t is not current:
                t.cancel()
                bg_tasks.append(t)
        self._guess_sessions.clear()
        self._tf_sessions.clear()
        self._recent_guess_cards.clear()
        self._cooldowns.clear()
        self._guess_index_cache = None
        if bg_tasks:
            await asyncio.gather(*bg_tasks, return_exceptions=True)

        self._recent_random_picks.clear()
        await self.data.close()
