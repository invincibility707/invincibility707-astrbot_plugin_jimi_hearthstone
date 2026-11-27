import asyncio
import base64
import binascii
import json
import re
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from time import monotonic
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import urlsplit

import aiohttp
from hearthstone.deckstrings import parse_deckstring

from .card_relations import find_derived_cards
from .deck_names import localize_deck_title
from .settings import Settings

CARDS_URL = "https://api.hearthstonejson.com/v1/latest"
ART_URL = "https://art.hearthstonejson.com/v1"
POSTS_URL = "https://hearthstone-decks.net/wp-json/wp/v2/posts"
FORMATS = {"标准": 3, "狂野": 13}
DAYS = {
    "1天": 1,
    "一天": 1,
    "24小时": 1,
    "7天": 7,
    "七天": 7,
    "一周": 7,
    "30天": 30,
    "一个月": 30,
}
DECK_FORMATS = {1: "狂野", 2: "标准", 3: "经典", 4: "幻变"}
CHINA_TIME = timezone(timedelta(hours=8))
CARD_CODE = re.compile(r"[A-Za-z0-9_]+")
DECK_CODE = re.compile(r"AAE[A-Za-z0-9+/]*={0,2}")
TOKEN_TYPES = {"SPELL", "MINION", "WEAPON", "LOCATION"}
INITIAL_HEROES = {
    "WARRIOR": ("HERO_01", 7),
    "SHAMAN": ("HERO_02", 1066),
    "ROGUE": ("HERO_03", 930),
    "PALADIN": ("HERO_04", 671),
    "HUNTER": ("HERO_05", 31),
    "DRUID": ("HERO_06", 274),
    "WARLOCK": ("HERO_07", 893),
    "MAGE": ("HERO_08", 637),
    "PRIEST": ("HERO_09", 813),
    "DEMONHUNTER": ("HERO_10", 56550),
    "DEATHKNIGHT": ("HERO_11", 78065),
}
HERO_CLASS_BY_DBF = {dbf: card_class for card_class, (_, dbf) in INITIAL_HEROES.items()}
HERO_PORTRAITS = {card_id for card_id, _ in INITIAL_HEROES.values()}


async def run_in_thread(function, *args):
    """Keep catalog parsing and image rendering off the event loop."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, function, *args)


class SourceError(Exception):
    """The upstream service failed or returned an unexpected response."""


class InvalidDeck(ValueError):
    """The input does not contain a supported Hearthstone deck code."""


@dataclass(frozen=True)
class Card:
    id: str
    dbf_id: int
    name: str
    cost: Optional[int]
    card_class: str
    rarity: str
    collectible: bool
    card_set: str
    card_type: str
    quest_reward: str = ""
    hero_power: int = 0


@dataclass(frozen=True)
class Deck:
    title: str
    cards: List[Tuple[int, int]]
    heroes: List[int]
    format: str
    sideboards: List[Tuple[int, int, int]]

    def hero_class(self, catalog: Dict[int, Card]) -> str:
        hero_id = self.heroes[0]
        hero = catalog.get(hero_id)
        return hero.card_class if hero else HERO_CLASS_BY_DBF.get(hero_id, "")


@dataclass(frozen=True)
class DeckEntry:
    title: str
    date: datetime
    url: str
    code: str


@dataclass(frozen=True)
class DeckPage:
    entries: List[DeckEntry]
    pages: int


def decode_deck(text: str) -> Deck:
    if len(text) > 16000:
        raise InvalidDeck

    # The game exports comment lines plus a standalone base64 code.
    lines = text.splitlines()
    title = next(
        (line.strip()[4:].strip() for line in lines if line.strip().startswith("### ")),
        "",
    )
    code = "".join(
        "".join(line.split()) for line in lines if not line.lstrip().startswith("#")
    )
    if not 12 <= len(code) <= 1024 or not DECK_CODE.fullmatch(code):
        raise InvalidDeck

    if not code.endswith("="):
        code += "=" * (-len(code) % 4)
    try:
        base64.b64decode(code, validate=True)
        cards, heroes, deck_format, sideboards = parse_deckstring(code)
    except (ValueError, TypeError, EOFError, binascii.Error) as exc:
        raise InvalidDeck from exc

    if (
        not 1 <= len(heroes) <= 4
        or not 1 <= sum(count for _, count in cards) <= 60
        or sum(count for _, count, _ in sideboards) > 60
        or any(card_id <= 0 or count <= 0 for card_id, count in cards)
        or any(card_id <= 0 or count <= 0 for card_id, count, _ in sideboards)
    ):
        raise InvalidDeck
    return Deck(title, cards, heroes, DECK_FORMATS.get(deck_format, "其他"), sideboards)


def name_key(name: str) -> str:
    text = unicodedata.normalize("NFKC", name).casefold()
    return "".join(character for character in text if character.isalnum())


def card_preference(card: Card) -> Tuple[int, str]:
    # Prefer the current Core printing when several collectible cards share a name.
    priorities = {"CORE": 0, "VANILLA": 2, "LEGACY": 3, "CORE_HIDDEN": 4}
    return priorities.get(card.card_set, 1), card.id


def match_cards(query: str, catalog: Dict[int, Card]) -> List[Card]:
    matches = {}
    tokens = []
    for card in catalog.values():
        if not card.collectible and card.card_type not in TOKEN_TYPES:
            continue
        key = name_key(card.name)
        if not card.collectible:
            if key == query:
                tokens.append(card)
            continue
        if key == query or (len(query) >= 2 and query in key):
            previous = matches.get(key)
            if previous is None or card_preference(card) < card_preference(previous):
                matches[key] = card
    if query in matches:
        return [matches[query]]
    if tokens:
        return [min(tokens, key=lambda card: (card.id != "GAME_005", card.dbf_id))]
    keys = sorted(matches, key=lambda key: (not key.startswith(query), len(key), key))
    return [matches[key] for key in keys[:8]]


class DeckCodeParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.code = ""

    def handle_starttag(self, tag, attrs):
        if self.code or tag != "input":
            return
        attributes = dict(attrs)
        value = (attributes.get("value") or "").strip()
        if re.fullmatch(r"code\d+", attributes.get("id") or "", re.I) and (
            12 <= len(value) <= 1024 and DECK_CODE.fullmatch(value)
        ):
            self.code = value


class HearthstoneData:
    def __init__(self, settings: Optional[Settings] = None):
        self.settings = settings or Settings()
        self._session: Optional[aiohttp.ClientSession] = None
        self._closed = False
        self._catalogs = {}
        self._catalog_lock = asyncio.Lock()
        self._tiles = OrderedDict()
        self._tile_bytes = 0
        self._tile_tasks = {}

    async def close(self):
        self._closed = True
        tasks = tuple(self._tile_tasks.values())
        self._tile_tasks.clear()
        self._catalogs.clear()
        self._tiles.clear()
        self._tile_bytes = 0
        for task in tasks:
            task.cancel()
        session, self._session = self._session, None
        try:
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            if session is not None:
                await session.close()

    async def _request(self, url: str, limit: int, *, params=None, timeout: float = 12):
        if self._closed:
            raise SourceError("插件已停止")
        if self._session is None:
            self._session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(limit=12, limit_per_host=8),
                trust_env=True,
                headers={"User-Agent": "AstrBot-Jimi-Hearthstone/1.0"},
            )
        try:
            async with self._session.get(
                url,
                params=params,
                timeout=aiohttp.ClientTimeout(total=timeout),
                allow_redirects=False,
            ) as response:
                body = bytearray()
                if response.status in {200, 400}:
                    async for chunk in response.content.iter_chunked(65536):
                        body.extend(chunk)
                        if len(body) > limit:
                            raise SourceError("上游响应过大")
                return response.status, response.headers, bytes(body)
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise SourceError(f"{urlsplit(url).hostname} 网络请求失败：{exc}") from exc

    async def catalog(self, locale: str = "zhCN") -> Dict[int, Card]:
        async with self._catalog_lock:
            if self._closed:
                raise SourceError("插件已停止")
            now = monotonic()
            stale_for = self.settings.catalog_stale_minutes * 60
            for key, (expires_at, _) in tuple(self._catalogs.items()):
                if now >= expires_at + stale_for:
                    del self._catalogs[key]
            cached = self._catalogs.get(locale)
            if cached and now < cached[0]:
                return cached[1]

            try:
                status, _, body = await self._request(
                    f"{CARDS_URL}/{locale}/cards.json", 32 * 1024 * 1024, timeout=20
                )
                if status != 200:
                    raise SourceError(f"HearthstoneJSON 卡牌目录 HTTP {status}")
                catalog = await run_in_thread(self._parse_catalog, body)
            except SourceError:
                if not self._closed and cached and monotonic() < cached[0] + stale_for:
                    return cached[1]
                raise

            if self._closed:
                raise SourceError("插件已停止")
            ttl = self.settings.catalog_ttl_minutes * 60
            if ttl:
                self._catalogs[locale] = (monotonic() + ttl, catalog)
            return catalog

    @staticmethod
    def _parse_catalog(body: bytes) -> Dict[int, Card]:
        try:
            data = json.loads(body)
        except (ValueError, UnicodeError) as exc:
            raise SourceError("HearthstoneJSON 卡牌目录无法解析") from exc
        if not isinstance(data, list):
            raise SourceError("HearthstoneJSON 卡牌目录格式异常")
        cards = {}
        for row in data:
            if not isinstance(row, dict):
                continue
            dbf_id, card_id, name = row.get("dbfId"), row.get("id"), row.get("name")
            if (
                not isinstance(dbf_id, int)
                or not isinstance(card_id, str)
                or not CARD_CODE.fullmatch(card_id)
                or not isinstance(name, str)
                or not name
            ):
                continue
            cost = row.get("cost")
            cards[dbf_id] = Card(
                card_id,
                dbf_id,
                name,
                cost if isinstance(cost, int) else None,
                row.get("cardClass", ""),
                row.get("rarity", ""),
                row.get("collectible") is True,
                row.get("set", ""),
                row.get("type", ""),
                row.get("questReward") or "",
                row.get("heroPowerDbfId") or 0,
            )
        if not cards:
            raise SourceError("HearthstoneJSON 卡牌目录为空")
        return cards

    async def find_cards(
        self, name: str, catalog: Optional[Dict[int, Card]] = None
    ) -> List[Card]:
        query = name_key(name)
        if not query:
            return []
        chinese = catalog if catalog is not None else await self.catalog()
        cards = await run_in_thread(match_cards, query, chinese)
        if cards or not re.search(r"[a-z]", query):
            return cards
        english = await self.catalog("enUS")
        cards = await run_in_thread(match_cards, query, english)
        # Keep English suggestions so users can refine an English partial query.
        if len(cards) == 1:
            return [chinese.get(cards[0].dbf_id, cards[0])]
        return cards

    async def derived_cards(self, card: Card, catalog: Dict[int, Card]) -> List[Card]:
        return await run_in_thread(find_derived_cards, card, catalog)

    async def card_image(self, card_id: str, resolution: int = 512) -> Optional[bytes]:
        language = self.settings.card_image_language
        locales = ("zhCN", "enUS") if language == "auto" else (language,)
        for locale in locales:
            status, _, body = await self._request(
                f"{ART_URL}/render/latest/{locale}/{resolution}x/{card_id}.png",
                4 * 1024 * 1024,
            )
            if status == 200 and body.startswith(b"\x89PNG\r\n\x1a\n"):
                return body
            if status != 404:
                raise SourceError(f"HearthstoneJSON 卡图响应异常 HTTP {status}")
        return None

    async def tiles(self, card_ids: Set[str]) -> Dict[str, bytes]:
        if self._closed:
            raise SourceError("插件已停止")
        now = monotonic()
        for card_id, (expires_at, picture) in tuple(self._tiles.items()):
            if now >= expires_at:
                del self._tiles[card_id]
                self._tile_bytes -= len(picture)
        pictures = await asyncio.gather(*(self._tile(card_id) for card_id in card_ids))
        return {card_id: picture for card_id, picture in pictures if picture}

    async def _tile(self, card_id: str) -> Tuple[str, bytes]:
        if self._closed:
            return card_id, b""
        cached = self._tiles.get(card_id)
        if cached:
            if monotonic() < cached[0]:
                self._tiles.move_to_end(card_id)
                return card_id, cached[1]
            del self._tiles[card_id]
            self._tile_bytes -= len(cached[1])
        task = self._tile_tasks.get(card_id)
        if task is None:
            task = asyncio.create_task(self._download_tile(card_id))
            self._tile_tasks[card_id] = task
        # A cancelled command should not cancel the download used by other commands.
        return card_id, await asyncio.shield(task)

    async def _download_tile(self, card_id: str) -> bytes:
        if card_id in HERO_PORTRAITS:
            path, signature = f"256x/{card_id}.jpg", b"\xff\xd8\xff"
        else:
            path, signature = f"tiles/{card_id}.png", b"\x89PNG\r\n\x1a\n"
        try:
            status, _, image = await self._request(
                f"{ART_URL}/{path}", 256 * 1024, timeout=6
            )
            if self._closed or status != 200 or not image.startswith(signature):
                return b""

            ttl = self.settings.artwork_ttl_minutes * 60
            capacity = self.settings.artwork_max_entries
            budget = self.settings.artwork_max_mib * 1024 * 1024
            if ttl and capacity and len(image) <= budget:
                self._tiles[card_id] = (monotonic() + ttl, image)
                self._tile_bytes += len(image)
                while len(self._tiles) > capacity or self._tile_bytes > budget:
                    _, (_, evicted) = self._tiles.popitem(last=False)
                    self._tile_bytes -= len(evicted)
            return image
        except SourceError:
            return b""
        finally:
            self._tile_tasks.pop(card_id, None)

    async def recent_decks(self, mode: str, days: int, page: int) -> DeckPage:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        start = now - timedelta(days=days)
        params = {
            "categories": FORMATS[mode],
            # An explicit offset makes WordPress query UTC rather than site-local time.
            "after": start.isoformat(),
            "before": now.isoformat(),
            "per_page": self.settings.page_size,
            "page": page,
            "orderby": "date",
            "order": "desc",
            "_fields": "date_gmt,link,title,content",
        }
        status, headers, body = await self._request(
            POSTS_URL, 2 * 1024 * 1024, params=params
        )
        if status == 400 and page > 1:
            try:
                error = json.loads(body)
            except ValueError as exc:
                raise SourceError("Hearthstone-Decks.net 卡组响应无法解析") from exc
            if (
                isinstance(error, dict)
                and error.get("code") == "rest_post_invalid_page_number"
            ):
                first_page = await self.recent_decks(mode, days, 1)
                return DeckPage([], first_page.pages)
        if status != 200:
            raise SourceError(f"Hearthstone-Decks.net 卡组接口 HTTP {status}")
        try:
            posts = json.loads(body)
            if not isinstance(posts, list):
                raise ValueError("posts is not a list")
            pages = int(headers["X-WP-TotalPages"])
            entries = [self._deck_entry(post, mode) for post in posts]
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise SourceError("Hearthstone-Decks.net 卡组响应无法解析") from exc
        return DeckPage(
            [entry for entry in entries if start <= entry.date <= now], pages
        )

    @staticmethod
    def _deck_entry(post: dict, mode: str) -> DeckEntry:
        date = datetime.fromisoformat(post["date_gmt"])
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        url = post["link"]
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc != "hearthstone-decks.net":
            raise ValueError("unexpected deck permalink")
        content_parser = DeckCodeParser()
        content_parser.feed(post["content"]["rendered"])
        title = unescape(re.sub(r"<[^>]*>", "", post["title"]["rendered"]))
        return DeckEntry(
            localize_deck_title(" ".join(title.split()), mode),
            date.astimezone(CHINA_TIME),
            url,
            content_parser.code,
        )
