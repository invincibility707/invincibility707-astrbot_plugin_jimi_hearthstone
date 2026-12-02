import asyncio
import random
from collections import OrderedDict, deque
from dataclasses import replace
from datetime import date, datetime
from typing import Dict, List, Optional, Set, Tuple

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import Image, Node, Nodes, Plain
from astrbot.api.star import Context, Star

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
RECENT_PICKS_MAX_SESSIONS = 128
RECENT_PICKS_PER_SESSION = 5
RANDOM_DECK_MAX_ATTEMPTS = 5
SCHEDULE_MAX_SLEEP_SECONDS = 30.0
SCHEDULE_SEND_DELAY_RANGE = (1.5, 3.0)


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
        self._recent_random_picks: OrderedDict = OrderedDict()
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
            "例如：/炉石单卡 火球术、/炉石卡组榜 狂野 7天 2、/随机卡组 娱乐"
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

    async def terminate(self):
        self._terminated = True
        task, self._scheduler_task = self._scheduler_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._recent_random_picks.clear()
        await self.data.close()
