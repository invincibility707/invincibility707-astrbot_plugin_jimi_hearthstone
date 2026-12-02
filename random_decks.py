import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional, Sequence, Tuple

from .deck_names import CLASSES

RANDOM_MODES = ("全部", "标准", "狂野")
RANDOM_DAYS = {
    "1天": 1,
    "一天": 1,
    "24小时": 1,
    "7天": 7,
    "七天": 7,
    "一周": 7,
    "30天": 30,
    "一个月": 30,
    "90天": 90,
    "三个月": 90,
}

# WordPress category IDs under Standard (3) and Wild (13) on Hearthstone-Decks.net.
CLASS_CATEGORIES: Dict[str, Dict[str, int]] = {
    "标准": {
        "DEATHKNIGHT": 777,
        "DEMONHUNTER": 212,
        "DRUID": 4,
        "HUNTER": 5,
        "MAGE": 6,
        "PALADIN": 7,
        "PRIEST": 8,
        "ROGUE": 9,
        "SHAMAN": 10,
        "WARLOCK": 11,
        "WARRIOR": 12,
    },
    "狂野": {
        "DEATHKNIGHT": 778,
        "DEMONHUNTER": 213,
        "DRUID": 14,
        "HUNTER": 15,
        "MAGE": 16,
        "PALADIN": 17,
        "PRIEST": 18,
        "ROGUE": 19,
        "SHAMAN": 20,
        "WARLOCK": 21,
        "WARRIOR": 22,
    },
}

CLASS_ALIASES: Dict[str, str] = {
    "死亡骑士": "DEATHKNIGHT",
    "死骑": "DEATHKNIGHT",
    "dk": "DEATHKNIGHT",
    "恶魔猎手": "DEMONHUNTER",
    "恶魔": "DEMONHUNTER",
    "瞎子": "DEMONHUNTER",
    "瞎": "DEMONHUNTER",
    "dh": "DEMONHUNTER",
    "德鲁伊": "DRUID",
    "小德": "DRUID",
    "德": "DRUID",
    "猎人": "HUNTER",
    "猎": "HUNTER",
    "法师": "MAGE",
    "法": "MAGE",
    "圣骑士": "PALADIN",
    "骑士": "PALADIN",
    "骑": "PALADIN",
    "牧师": "PRIEST",
    "牧": "PRIEST",
    "潜行者": "ROGUE",
    "盗贼": "ROGUE",
    "贼": "ROGUE",
    "萨满祭司": "SHAMAN",
    "萨满": "SHAMAN",
    "萨": "SHAMAN",
    "术士": "WARLOCK",
    "术": "WARLOCK",
    "战士": "WARRIOR",
    "战": "WARRIOR",
}

STYLE_ALIASES: Dict[str, str] = {
    "娱乐": "娱乐",
    "整活": "娱乐",
    "趣味": "娱乐",
    "冷门": "娱乐",
    "黑科技": "娱乐",
    "奇葩": "娱乐",
    "上分": "上分",
    "强度": "上分",
    "热门": "上分",
    "主流": "上分",
    "冲分": "上分",
    "高胜率": "上分",
    "前百": "上分",
    "传说": "上分",
    "快攻": "快攻",
    "速攻": "快攻",
    "打脸": "快攻",
    "铺场": "快攻",
    "控制": "控制",
    "慢速": "控制",
    "后期": "控制",
    "防": "控制",
    "组合技": "组合技",
    "otk": "组合技",
    "奇迹": "组合技",
    "无限": "组合技",
    "宇宙": "宇宙",
    "雷诺": "宇宙",
    "40": "40",
    "40卡": "40",
    "雷纳索尔": "40",
    "王子": "40",
    "任务": "任务",
    "任务线": "任务",
}

HELP_WORDS = {"帮助", "help", "-h", "--help", "?", "？"}

_RANK_RE = re.compile(r"#(\d+)\s+legend\b", re.IGNORECASE)
_SCORE_RE = re.compile(r"\(Score:\s*(\d+)\s*[-–]\s*(\d+)\)", re.IGNORECASE)
_CLASS_SUFFIX_RE = re.compile(
    r"(?:^| )(?P<name>death knight|demon hunter|druid|hunter|mage|paladin|priest|rogue|shaman|warlock|warrior)$",
    re.IGNORECASE,
)

# Style matchers run against normalized English archetype titles before "#<rank> Legend".
_FUN_RE = re.compile(
    r"(?:^|[\s/-])(?:"
    r"yogg|thief|burgle|tess|mill|casino|boar|elwynn boar|mecha'thun|exodia|"
    r"togwaggle|hostage|dead man's hand|lpg|galaxy|rafaam|chef|egg|clone|astral|"
    r"etc|e\.t\.c\.|shudderwock|chad|infinity|infinite|shreds|manastorm|velarok|"
    r"whizbang|renounce|summoner|meme|fun|big|pure"
    r")(?=$|[\s/-])",
    re.IGNORECASE,
)
_AGGRO_RE = re.compile(
    r"(?:^|[\s/-])(?:"
    r"aggro|face|pirate|token|zoo|shadow|burn|discard|murloc|treant|secret|"
    r"tempo|imp|enrage|mech|beast|cta|sneaky|aura"
    r")(?=$|[\s/-])",
    re.IGNORECASE,
)
_CONTROL_RE = re.compile(
    r"(?:^|[\s/-])(?:"
    r"control|reno|renathal|blood|odyn|hostage|big|shudderwock|rainbow|"
    r"holy|astral|armor|dead man's hand|highlander|quest|questline|lpg"
    r")(?=$|[\s/-])",
    re.IGNORECASE,
)
_COMBO_RE = re.compile(
    r"(?:^|[\s/-])(?:"
    r"combo|otk|miracle|exodia|mecha'thun|boar|elwynn boar|mill|togwaggle|"
    r"flamewaker|nazmani|lynessa|illusionist|clone|deios|infinity|infinite|"
    r"shudderwock|burn|c'thun|mine|spell"
    r")(?=$|[\s/-])",
    re.IGNORECASE,
)
_RENO_RE = re.compile(r"(?:^|[\s/-])(?:reno|highlander)(?=$|[\s/-])", re.IGNORECASE)
_RENATHAL_RE = re.compile(r"(?:^|[\s/-])renathal(?=$|[\s/-])", re.IGNORECASE)
_QUEST_RE = re.compile(r"(?:^|[\s/-])(?:quest|questline|seed)(?=$|[\s/-])", re.IGNORECASE)


@dataclass(frozen=True)
class RandomDeckQuery:
    mode: str
    days: int
    style: Optional[str] = None
    hero_class: Optional[str] = None
    explicit_mode: bool = False
    explicit_days: bool = False


@dataclass(frozen=True)
class DeckCandidate:
    post_id: int
    mode: str
    date: datetime
    url: str
    raw_title: str
    title: str
    categories: Tuple[int, ...] = ()
    rank: Optional[int] = None
    wins: Optional[int] = None
    losses: Optional[int] = None

    @property
    def archetype(self) -> str:
        normalized = self.raw_title.replace("’", "'").replace("‘", "'")
        rank = _RANK_RE.search(normalized)
        head = normalized[: rank.start()] if rank else normalized
        return " ".join(head.split())


def extract_rank_and_score(
    raw_title: str,
) -> Tuple[Optional[int], Optional[int], Optional[int]]:
    rank_match = _RANK_RE.search(raw_title)
    rank = int(rank_match.group(1)) if rank_match else None
    score_match = _SCORE_RE.search(raw_title)
    if score_match:
        return rank, int(score_match.group(1)), int(score_match.group(2))
    return rank, None, None


def random_deck_usage(default_mode: str, default_days: int) -> str:
    mode_hint = "标准与狂野" if default_mode == "全部" else default_mode
    return (
        "/随机卡组 [赛制] [风格] [职业] [时间]（可自由组合，顺序不限）\n"
        "赛制：标准、狂野\n"
        "风格：娱乐、上分、快攻、控制、组合技、宇宙、40、任务\n"
        "职业：死亡骑士(DK)、恶魔猎手(DH)、德鲁伊、猎人、法师、圣骑士、牧师、潜行者(贼)、萨满、术士、战士\n"
        "时间：1天、7天、30天、90天\n"
        f"默认从{mode_hint}近 {default_days} 天卡组中随机抽取。\n"
        "例如：/随机卡组、/随机卡组 娱乐、/随机卡组 狂野 娱乐 术士、/随机卡组 标准 上分 法师"
    )


def parse_random_deck_args(
    args: Sequence[str], default_mode: str, default_days: int
) -> Tuple[Optional[RandomDeckQuery], Optional[str]]:
    usage = random_deck_usage(default_mode, default_days)
    if len(args) > 4:
        return None, usage

    mode: Optional[str] = None
    style: Optional[str] = None
    hero_class: Optional[str] = None
    days: Optional[int] = None

    for raw in args:
        token = raw.strip()
        lowered = token.casefold()
        if lowered in HELP_WORDS:
            return None, usage
        if token in RANDOM_MODES:
            if mode is not None:
                return None, f"赛制参数重复或冲突。\n{usage}"
            mode = token
            continue
        if token in RANDOM_DAYS:
            if days is not None:
                return None, f"时间参数重复或冲突。\n{usage}"
            days = RANDOM_DAYS[token]
            continue
        matched_style = STYLE_ALIASES.get(lowered)
        if matched_style is not None:
            if style is not None:
                return None, f"风格参数重复或冲突。\n{usage}"
            style = matched_style
            continue
        matched_class = CLASS_ALIASES.get(lowered)
        if matched_class is not None:
            if hero_class is not None:
                return None, f"职业参数重复或冲突。\n{usage}"
            hero_class = matched_class
            continue
        return None, f"无法识别的选项「{token}」。\n{usage}"

    return (
        RandomDeckQuery(
            mode=mode or default_mode,
            days=days if days is not None else default_days,
            style=style,
            hero_class=hero_class,
            explicit_mode=mode is not None,
            explicit_days=days is not None,
        ),
        None,
    )


def describe_query(query: RandomDeckQuery) -> str:
    parts = []
    if query.mode != "全部":
        parts.append(query.mode)
    if query.style:
        parts.append(query.style)
    if query.hero_class:
        parts.append(CLASSES.get(query.hero_class, query.hero_class))
    prefix = "".join(parts) if parts else ""
    return f"近 {query.days} 天的{prefix}卡组"


def _matches_class(candidate: DeckCandidate, hero_class: str) -> bool:
    cat_id = CLASS_CATEGORIES.get(candidate.mode, {}).get(hero_class)
    if cat_id is not None and cat_id in candidate.categories:
        return True
    match = _CLASS_SUFFIX_RE.search(candidate.archetype)
    if match is None:
        return False
    return match.group("name").replace(" ", "").upper() == hero_class


def _is_high_winrate(candidate: DeckCandidate) -> bool:
    if candidate.wins is None or candidate.losses is None:
        return False
    total = candidate.wins + candidate.losses
    return total >= 20 and candidate.wins / total >= 0.60


def filter_candidates(
    candidates: Sequence[DeckCandidate],
    style: Optional[str] = None,
    hero_class: Optional[str] = None,
) -> List[DeckCandidate]:
    pool = (
        [item for item in candidates if _matches_class(item, hero_class)]
        if hero_class
        else list(candidates)
    )
    if not pool or not style:
        return pool

    counts = Counter((item.mode, item.archetype.casefold()) for item in pool)

    if style == "娱乐":
        # Prefer iconic fun/gimmick archetypes; include rare non-aggro off-meta lists as fallback.
        primary = [item for item in pool if _FUN_RE.search(item.archetype)]
        off_meta = [
            item
            for item in pool
            if counts[(item.mode, item.archetype.casefold())] == 1
            and not _AGGRO_RE.search(item.archetype)
        ]
        if primary:
            # Blend in rare off-meta decks when primary pool is small so narrow queries stay varied.
            if len(primary) < 4 and off_meta:
                seen = {item.post_id for item in primary}
                return primary + [item for item in off_meta if item.post_id not in seen]
            return primary
        return off_meta

    if style == "上分":
        primary = [
            item
            for item in pool
            if (item.rank is not None and item.rank <= 50)
            or (
                item.rank is not None
                and item.rank <= 100
                and counts[(item.mode, item.archetype.casefold())] >= 2
            )
            or _is_high_winrate(item)
        ]
        if primary:
            return primary
        fallback = [item for item in pool if item.rank is not None and item.rank <= 200]
        return fallback or pool

    matchers = {
        "快攻": _AGGRO_RE,
        "控制": _CONTROL_RE,
        "组合技": _COMBO_RE,
        "宇宙": _RENO_RE,
        "40": _RENATHAL_RE,
        "任务": _QUEST_RE,
    }
    matcher = matchers.get(style)
    if matcher is None:
        return pool
    return [item for item in pool if matcher.search(item.archetype)]
