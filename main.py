import asyncio
import random
from collections import OrderedDict, deque
from dataclasses import replace
from typing import Dict, List, Optional, Tuple

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import Image, Node, Nodes, Plain
from astrbot.api.star import Context, Star

from .hearthstone_data import (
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
    describe_query,
    parse_random_deck_args,
    random_deck_usage,
)
from .render import FontUnavailable, render_deck
from .settings import Settings

PLUGIN_NAME = "基米炉石传说助手"
RECENT_PICKS_MAX_SESSIONS = 128
RECENT_PICKS_PER_SESSION = 5
RANDOM_DECK_MAX_ATTEMPTS = 5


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
        recent = self._recent_random_picks.get(session_key)
        fresh = [
            item for item in candidates if not recent or item.post_id not in recent
        ]
        stale = [item for item in candidates if recent and item.post_id in recent]
        random.shuffle(fresh)
        random.shuffle(stale)
        ordered = fresh + stale

        chosen: Optional[Tuple[int, DeckEntry, Deck]] = None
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
            chosen = (candidate.post_id, entry, replace(deck, title=entry.title))
            break

        if chosen is None:
            if last_source_error is not None:
                yield event.plain_result("暂时无法获取随机卡组详情，请稍后再试。")
            else:
                yield event.plain_result("抽到的卡组代码暂不可用，请重试一次。")
            return

        post_id, entry, deck = chosen
        self._record_random_pick(session_key, post_id)

        text = self._format_deck_text(entry, self.settings.random_include_source_link)
        content = [Plain(f"{text}\n\n{entry.code}")]
        if self.settings.random_include_deck_images:
            try:
                catalog, tiles = await self._deck_art([deck])
            except SourceError as exc:
                logger.warning(f"炉石随机卡组卡牌资料查询失败：{exc}")
                yield event.plain_result(
                    "暂时无法读取卡牌资料来生成卡组图片，请稍后再试。"
                )
                return
            try:
                picture = await run_in_thread(
                    render_deck, deck, catalog, tiles, self.settings.font_file
                )
            except FontUnavailable:
                logger.warning(f"{PLUGIN_NAME}缺少可用的中文字体")
                yield event.plain_result(
                    "卡组出图需要中文字体，请联系管理员检查插件安装说明。"
                )
                return
            except OSError as exc:
                logger.warning(f"炉石随机卡组出图失败（{entry.url}）：{exc}")
                yield event.plain_result("卡组图片生成失败，请稍后再试。")
                return
            finally:
                del catalog, tiles
            content.append(Image.fromBytes(picture))
            del picture

        yield event.chain_result(content)

    async def terminate(self):
        self._recent_random_picks.clear()
        await self.data.close()
