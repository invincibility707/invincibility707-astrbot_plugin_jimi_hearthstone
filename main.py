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
            "/炉石卡组榜 [标准|狂野] [1天|7天|30天] [页码]\n"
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
        self._guess_store = GuessLeaderboardStore(_resolve_plugin_data_dir())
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

    @filter.command("炉石")
    async def hearthstone_help(self, event: AstrMessageEvent):
        """查看基米炉石传说助手的命令。"""
        yield event.plain_result(
            f"{PLUGIN_NAME}\n"
            "/炉石卡组 <卡组代码>  生成卡组图片\n"
            "/炉石单卡 <卡名>  查询单卡图片\n"
            f"{self._deck_list_usage}\n"
            "/随机卡组 [标准|狂野] [娱乐|上分|快攻|控制|组合技|宇宙|40|任务] [职业] [1天|7天|30天|90天]\n"
            "/猜卡 [热门|标准|狂野|传说|全卡池] [裁剪|马赛克|剪影]  残图线索猜猜乐（/猜卡提示、/不猜了、/猜卡榜）\n"
            "例如：/炉石单卡 火球术、/炉石卡组榜 狂野 7天 2、/随机卡组 娱乐、/猜卡"
        )

    @filter.command("炉石卡组")
    async def deck_image(self, event: AstrMessageEvent):
        """将卡组代码转换成包含主牌和备牌的图片。"""
        body = command_body(event)
        if not body:
            yield event.plain_result("用法：/炉石卡组 <卡组代码>")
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

    @filter.command("炉石单卡")
    async def card_image(self, event: AstrMessageEvent):
        """按简体中文或英文卡名查询单卡及衍生卡图片。"""
        name = command_body(event)
        if not name or len(name) > 100:
            yield event.plain_result(
                "用法：/炉石单卡 <卡名>，例如 /炉石单卡 雷诺·杰克逊"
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

    @filter.command("炉石卡组榜")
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
        if not self._guess_sessions:
            return
        session_key, _, group_id, sender_id, sender_name = (
            self._guess_session_identity(event)
        )
        session = self._guess_sessions.get(session_key)
        if session is None or session.finished:
            return

        raw_text = (event.get_message_str() or "").strip()
        if not raw_text or raw_text[0] in ("/", "!", "！", "\\"):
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

    async def terminate(self):
        self._terminated = True
        task, self._scheduler_task = self._scheduler_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        guess_tasks = []
        current = asyncio.current_task()
        for session in tuple(self._guess_sessions.values()):
            session.finished = True
            for attr in ("timeout_task", "riddle_task"):
                t = getattr(session, attr, None)
                setattr(session, attr, None)
                if t is not None and t is not current:
                    t.cancel()
                    guess_tasks.append(t)
        self._guess_sessions.clear()
        self._recent_guess_cards.clear()
        self._guess_index_cache = None
        if guess_tasks:
            await asyncio.gather(*guess_tasks, return_exceptions=True)

        self._recent_random_picks.clear()
        await self.data.close()
