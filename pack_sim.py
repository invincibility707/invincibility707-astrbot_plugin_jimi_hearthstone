import random
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .fun_store import PityState, UserPackProfile
from .guess_card import EXCLUDED_GUESS_SETS, PLAYABLE_TYPES, SET_INFO, STANDARD_SETS
from .hearthstone_data import Card

# Ordered newest -> oldest for default "最新" and alias matching.
EXPANSION_ORDER = (
    "BE",
    "ESCAPEFROM_VIOLET_HOLD",
    "CATACLYSM",
    "TIME_TRAVEL",
    "THE_LOST_CITY",
    "EMERALD_DREAM",
    "SPACE",
    "ISLAND_VACATION",
    "WHIZBANGS_WORKSHOP",
    "WILD_WEST",
    "TITANS",
    "BATTLE_OF_THE_BANDS",
    "RETURN_OF_THE_LICH_KING",
    "REVENDRETH",
    "THE_SUNKEN_CITY",
    "ALTERAC_VALLEY",
    "STORMWIND",
    "THE_BARRENS",
    "DARKMOON_FAIRE",
    "SCHOLOMANCE",
    "BLACK_TEMPLE",
    "DRAGONS",
    "ULDUM",
    "DALARAN",
    "TROLL",
    "BOOMSDAY",
    "GILNEAS",
    "LOOTAPALOOZA",
    "ICECROWN",
    "UNGORO",
    "GANGS",
    "OG",
    "TGT",
    "GVG",
    "EXPERT1",
)

EXPANSION_ALIASES: Dict[str, str] = {
    "黑暗帝国": "BE",
    "黑暗帝国的统治": "BE",
    "be": "BE",
    "紫罗兰": "ESCAPEFROM_VIOLET_HOLD",
    "紫罗兰监狱": "ESCAPEFROM_VIOLET_HOLD",
    "逃离紫罗兰监狱": "ESCAPEFROM_VIOLET_HOLD",
    "大灾变": "CATACLYSM",
    "大地的裂变": "CATACLYSM",
    "大地裂变": "CATACLYSM",
    "时间流": "TIME_TRAVEL",
    "穿越时间流": "TIME_TRAVEL",
    "龟途": "THE_LOST_CITY",
    "安戈洛龟途": "THE_LOST_CITY",
    "失落之城": "THE_LOST_CITY",
    "翡翠": "EMERALD_DREAM",
    "翡翠梦境": "EMERALD_DREAM",
    "漫游翡翠梦境": "EMERALD_DREAM",
    "深暗": "SPACE",
    "深暗领域": "SPACE",
    "星际": "SPACE",
    "胜地": "ISLAND_VACATION",
    "胜地历险记": "ISLAND_VACATION",
    "威兹班": "WHIZBANGS_WORKSHOP",
    "工坊": "WHIZBANGS_WORKSHOP",
    "威兹班的工坊": "WHIZBANGS_WORKSHOP",
    "荒芜之地": "WILD_WEST",
    "决战荒芜之地": "WILD_WEST",
    "泰坦": "TITANS",
    "泰坦诸神": "TITANS",
    "音乐节": "BATTLE_OF_THE_BANDS",
    "传奇音乐节": "BATTLE_OF_THE_BANDS",
    "巫妖王": "RETURN_OF_THE_LICH_KING",
    "巫妖王的进军": "RETURN_OF_THE_LICH_KING",
    "纳斯利亚堡": "REVENDRETH",
    "悬案": "REVENDRETH",
    "沉没之城": "THE_SUNKEN_CITY",
    "探寻沉没之城": "THE_SUNKEN_CITY",
    "奥特兰克": "ALTERAC_VALLEY",
    "暴风城": "STORMWIND",
    "贫瘠之地": "THE_BARRENS",
    "暗月": "DARKMOON_FAIRE",
    "马戏团": "DARKMOON_FAIRE",
    "通灵": "SCHOLOMANCE",
    "通灵学园": "SCHOLOMANCE",
    "外域": "BLACK_TEMPLE",
    "外域的灰烬": "BLACK_TEMPLE",
    "巨龙": "DRAGONS",
    "巨龙降临": "DRAGONS",
    "奥丹姆": "ULDUM",
    "奥丹姆奇兵": "ULDUM",
    "暗影崛起": "DALARAN",
    "达拉然": "DALARAN",
    "大乱斗": "TROLL",
    "拉斯塔哈": "TROLL",
    "砰砰": "BOOMSDAY",
    "砰砰计划": "BOOMSDAY",
    "女巫森林": "GILNEAS",
    "狗头人": "LOOTAPALOOZA",
    "冰封王座": "ICECROWN",
    "安戈洛": "UNGORO",
    "勇闯安戈洛": "UNGORO",
    "加基森": "GANGS",
    "古神": "OG",
    "上古之神": "OG",
    "冠军的试炼": "TGT",
    "tgt": "TGT",
    "地精大战侏儒": "GVG",
    "gvg": "GVG",
    "经典": "EXPERT1",
    "经典包": "EXPERT1",
    "经典系列": "EXPERT1",
}

GOLDEN_TOKENS = {"金包", "金色", "金色包", "全金", "金"}
DISENCHANT_DUST = {
    ("COMMON", False, False): 5,
    ("COMMON", True, False): 50,
    ("RARE", False, False): 20,
    ("RARE", True, False): 100,
    ("EPIC", False, False): 100,
    ("EPIC", True, False): 400,
    ("LEGENDARY", False, False): 400,
    ("LEGENDARY", True, False): 1600,
    ("LEGENDARY", False, True): 1600,
    ("LEGENDARY", True, True): 1600,
}


@dataclass(frozen=True)
class PulledCard:
    card: Card
    rarity: str
    is_golden: bool = False
    is_signature: bool = False

    @property
    def dust(self) -> int:
        return DISENCHANT_DUST.get(
            (self.rarity, self.is_golden, self.is_signature), 5
        )


@dataclass(frozen=True)
class PackResult:
    set_code: str
    set_name: str
    is_golden_pack: bool
    cards: Tuple[PulledCard, ...]
    dust: int
    hit_legendary: bool
    hit_pity_legendary: bool
    verdict: str


@dataclass(frozen=True)
class PackBatchResult:
    set_code: str
    set_name: str
    pity_key: str
    is_golden_pack: bool
    packs: Tuple[PackResult, ...]
    new_pity: PityState
    total_dust: int
    legendaries: int
    golden_legendaries: int
    signatures: int
    epics: int
    verdict: str
    pity_hint: str


def build_packable_pools(
    catalog: Dict[int, Card],
) -> Dict[str, Dict[str, List[Card]]]:
    pools: Dict[str, Dict[str, List[Card]]] = {}
    seen_per_set: Dict[str, set] = {}
    for card in catalog.values():
        if (
            not card.collectible
            or card.card_type not in PLAYABLE_TYPES
            or card.card_set in EXCLUDED_GUESS_SETS
            or card.rarity not in {"COMMON", "RARE", "EPIC", "LEGENDARY"}
        ):
            continue
        by_rarity = pools.setdefault(
            card.card_set, {"COMMON": [], "RARE": [], "EPIC": [], "LEGENDARY": []}
        )
        seen = seen_per_set.setdefault(card.card_set, set())
        if card.name in seen:
            continue
        seen.add(card.name)
        by_rarity[card.rarity].append(card)

    return {
        code: buckets
        for code, buckets in pools.items()
        if all(len(buckets[r]) >= 1 for r in ("COMMON", "RARE", "EPIC", "LEGENDARY"))
        and sum(len(v) for v in buckets.values()) >= 12
    }


def resolve_pack_selection(
    args: Sequence[str],
    packable_pools: Dict[str, Dict[str, List[Card]]],
    rng: Optional[random.Random] = None,
) -> Tuple[Optional[Tuple[str, str, bool]], Optional[str]]:
    if not packable_pools:
        return None, "当前卡牌目录暂无可用的扩展包卡池。"

    r = rng or random
    is_golden = False
    set_tokens: List[str] = []
    for raw in args:
        token = raw.strip()
        if not token:
            continue
        if token.casefold() in {"帮助", "help", "?", "？"}:
            return None, pack_usage()
        if token in GOLDEN_TOKENS:
            is_golden = True
            continue
        set_tokens.append(token)

    if len(set_tokens) > 1:
        return None, f"扩展包参数过多。\n{pack_usage()}"

    chosen_code: Optional[str] = None
    if not set_tokens or set_tokens[0] in {"最新", "新包"}:
        for code in EXPANSION_ORDER:
            if code in packable_pools:
                chosen_code = code
                break
        if chosen_code is None:
            chosen_code = sorted(packable_pools)[0]
    elif set_tokens[0] == "标准":
        std_codes = [c for c in EXPANSION_ORDER if c in STANDARD_SETS and c in packable_pools]
        chosen_code = r.choice(std_codes) if std_codes else sorted(packable_pools)[0]
    elif set_tokens[0] == "随机":
        chosen_code = r.choice(sorted(packable_pools))
    else:
        query = set_tokens[0].casefold()
        direct = EXPANSION_ALIASES.get(query)
        if direct and direct in packable_pools:
            chosen_code = direct
        elif query.upper() in packable_pools:
            chosen_code = query.upper()
        else:
            for code in packable_pools:
                _, cname = SET_INFO.get(code, (None, code))
                if query in cname.casefold():
                    chosen_code = code
                    break
        if chosen_code is None:
            return (
                None,
                f"未找到扩展包「{set_tokens[0]}」。可选示例：最新、标准、经典、随机、暗月、翡翠梦境、大地的裂变、黑暗帝国，或加「金包」。",
            )

    _, set_name = SET_INFO.get(chosen_code, (None, chosen_code))
    return (chosen_code, set_name, is_golden), None


def pack_usage() -> str:
    return (
        "/开包 [扩展包名|最新|标准|经典|随机] [金包]\n"
        "/五连抽 [扩展包名|最新|标准|经典|随机] [金包]\n"
        "/欧非鉴定  查看个人累计开包出橙率与保底进度\n"
        "例如：/开包、/开包 经典、/开包 金包、/五连抽 翡翠梦境"
    )


def _legendary_pack_chance(pity: PityState) -> Tuple[float, bool]:
    """Return (probability_for_this_pack, is_hard_pity)."""
    if not pity.first_ten_done:
        pack_no = pity.total_opened + 1
        if pack_no >= 10:
            return 1.0, True
        if pack_no >= 7:
            return 0.14 + (pack_no - 7) * 0.12, False
        return 0.055, False

    since = pity.since_legendary + 1
    if since >= 40:
        return 1.0, True
    if since >= 30:
        # Smooth Blizzard-like soft pity ramp from pack 30..39.
        return min(0.85, 0.055 + (since - 29) * 0.075), False
    return 0.05, False


def _epic_pack_chance(pity: PityState) -> Tuple[float, bool]:
    since = pity.since_epic + 1
    if since >= 10:
        return 1.0, True
    if since >= 8:
        return 0.45, False
    return 0.21, False


def _upgrade_finish(rarity: str, is_golden_pack: bool, rng: random.Random) -> Tuple[bool, bool]:
    if is_golden_pack:
        if rarity == "LEGENDARY" and rng.random() < 0.15:
            return True, True
        return True, False
    if rarity == "LEGENDARY":
        roll = rng.random()
        if roll < 0.08:
            return False, True
        if roll < 0.18:
            return True, False
        return False, False
    gold_rates = {"EPIC": 0.065, "RARE": 0.060, "COMMON": 0.022}
    return rng.random() < gold_rates.get(rarity, 0.02), False


def _single_pack_verdict(cards: Sequence[PulledCard], dust: int, is_golden_pack: bool) -> str:
    legs = [c for c in cards if c.rarity == "LEGENDARY"]
    sigs = [c for c in cards if c.is_signature]
    glegs = [c for c in legs if c.is_golden and not c.is_signature]
    epics = [c for c in cards if c.rarity == "EPIC"]
    if sigs and len(legs) >= 2:
        return "神谕降临！异画双黄蛋，群友已集体报警！"
    if sigs:
        return "异画天选之人！这波建议直接截屏传家！"
    if len(legs) >= 3:
        return "三橙神包！！暴雪发牌员是你家亲戚？"
    if len(legs) == 2:
        return "双黄蛋欧皇！今晚请全群喝奶茶不过分吧？"
    if glegs:
        return "璀璨金橙闪瞎全场！1600 尘稳稳落袋！"
    if legs:
        return "金光一闪，稳稳出橙！血统纯正！"
    if len(epics) >= 2:
        return "双紫开怀，虽然没橙但也是优质好包。"
    if epics:
        return "一紫保底不亏，离下张橙卡又近了一步。"
    if not is_golden_pack and dust <= 40:
        return "经典的「四白一蓝 40 尘」，炉石最纯正的非酋味道。"
    return "中规中矩的小包，稳健攒保底中。"


def _batch_verdict(
    packs: Sequence[PackResult], total_dust: int, legendaries: int, signatures: int, is_golden_pack: bool
) -> str:
    if len(packs) == 1:
        return packs[0].verdict
    if signatures >= 1:
        return f"五连抽狂揽 {signatures} 张异画！欧皇附体，建议全群禁言三分钟！"
    if legendaries >= 3:
        return f"五连 {legendaries} 橙！这是把全群的欧气都抽干了！"
    if legendaries == 2:
        return "五连双橙大丰收，稳赚不亏！"
    if legendaries == 1:
        return "五连顺利见橙，血统在线。"
    avg = total_dust / max(1, len(packs))
    if not is_golden_pack and avg <= 55:
        return "五连颗粒无橙、满屏蓝天白云……建议去洗把脸再来。"
    return "五连稳健铺垫保底，下一包大概率金光一闪！"


def format_pity_hint(pity: PityState, is_golden_pack: bool) -> str:
    label = "金橙" if is_golden_pack else "橙卡"
    if not pity.first_ten_done:
        remain = max(1, 10 - pity.total_opened)
        return f"首次 10 包必出{label}：已开 {pity.total_opened} 包，最多还差 {remain} 包"
    remain = max(1, 40 - pity.since_legendary)
    return f"40 包硬保底：已垫 {pity.since_legendary} 包未出{label}，最多还差 {remain} 包"


def open_packs(
    *,
    set_code: str,
    set_name: str,
    pool: Dict[str, List[Card]],
    pity: PityState,
    count: int = 1,
    is_golden_pack: bool = False,
    rng: Optional[random.Random] = None,
) -> PackBatchResult:
    r = rng or random.Random()
    cur = pity
    packs: List[PackResult] = []
    total_dust = 0
    total_legs = 0
    total_glegs = 0
    total_sigs = 0
    total_epics = 0

    for _ in range(max(1, min(count, 5))):
        leg_prob, leg_hard = _legendary_pack_chance(cur)
        epic_prob, epic_hard = _epic_pack_chance(cur)

        rarities: List[str] = []
        hit_pity_leg = False
        if r.random() < leg_prob:
            rarities.append("LEGENDARY")
            hit_pity_leg = leg_hard
        if len(rarities) < 5 and r.random() < epic_prob:
            rarities.append("EPIC")

        while len(rarities) < 5:
            roll = r.random()
            if roll < 0.011:
                rarities.append("LEGENDARY")
            elif roll < 0.053:
                rarities.append("EPIC")
            elif roll < 0.281:
                rarities.append("RARE")
            else:
                rarities.append("COMMON")

        # Guarantee at least 1 Rare+ in every 5-card pack.
        if all(rar == "COMMON" for rar in rarities):
            rarities[-1] = "RARE"

        r.shuffle(rarities)
        chosen: List[PulledCard] = []
        used_ids = set()
        for rar in rarities:
            bucket = pool.get(rar) or pool["COMMON"]
            fresh = [c for c in bucket if c.id not in used_ids]
            card = r.choice(fresh or bucket)
            used_ids.add(card.id)
            is_gold, is_sig = _upgrade_finish(rar, is_golden_pack, r)
            chosen.append(PulledCard(card, rar, is_gold, is_sig))

        # Sort display order subtly: keep excitement while showing all 5 cards.
        pack_dust = sum(c.dust for c in chosen)
        pack_legs = sum(1 for c in chosen if c.rarity == "LEGENDARY")
        pack_glegs = sum(
            1 for c in chosen if c.rarity == "LEGENDARY" and c.is_golden and not c.is_signature
        )
        pack_sigs = sum(1 for c in chosen if c.is_signature)
        pack_epics = sum(1 for c in chosen if c.rarity == "EPIC")

        cur = PityState(
            total_opened=cur.total_opened + 1,
            first_ten_done=cur.first_ten_done or pack_legs > 0,
            since_legendary=0 if pack_legs > 0 else cur.since_legendary + 1,
            since_epic=0 if pack_epics > 0 else cur.since_epic + 1,
        )

        verdict = _single_pack_verdict(chosen, pack_dust, is_golden_pack)
        packs.append(
            PackResult(
                set_code=set_code,
                set_name=set_name,
                is_golden_pack=is_golden_pack,
                cards=tuple(chosen),
                dust=pack_dust,
                hit_legendary=pack_legs > 0,
                hit_pity_legendary=hit_pity_leg,
                verdict=verdict,
            )
        )
        total_dust += pack_dust
        total_legs += pack_legs
        total_glegs += pack_glegs
        total_sigs += pack_sigs
        total_epics += pack_epics

    pity_key = f"GOLD:{set_code}" if is_golden_pack else set_code
    return PackBatchResult(
        set_code=set_code,
        set_name=set_name,
        pity_key=pity_key,
        is_golden_pack=is_golden_pack,
        packs=tuple(packs),
        new_pity=cur,
        total_dust=total_dust,
        legendaries=total_legs,
        golden_legendaries=total_glegs,
        signatures=total_sigs,
        epics=total_epics,
        verdict=_batch_verdict(
            packs, total_dust, total_legs, total_sigs, is_golden_pack
        ),
        pity_hint=format_pity_hint(cur, is_golden_pack),
    )


def format_luck_report(profile: Optional[UserPackProfile], fallback_name: str) -> str:
    if profile is None or profile.total_packs == 0:
        return f"{fallback_name} 还没有开过包，发送 /开包 或 /五连抽 开始欧非鉴定吧！"

    avg_dust = profile.total_dust / profile.total_packs
    leg_rate = (profile.legendaries / profile.total_packs) * 100
    if profile.signatures > 0 or leg_rate >= 11.0:
        title = "传说级欧皇（建议查成分）"
    elif leg_rate >= 7.0 or avg_dust >= 135:
        title = "纯血欧洲人"
    elif leg_rate >= 4.2 or avg_dust >= 90:
        title = "标准亚洲人"
    else:
        title = "非洲酋长（保底守护者）"

    lines = [
        f"【欧非鉴定报告 · {profile.name}】",
        f"鉴定称号：{title}",
        f"累计开包：{profile.total_packs} 包 · 累计粉尘：{profile.total_dust} 尘（均包 {avg_dust:.1f} 尘）",
        f"出货统计：橙卡 {profile.legendaries} 张（金橙 {profile.golden_legendaries} · 异画 {profile.signatures}）· 紫卡 {profile.epics} 张",
        f"单包最高：{profile.best_pack_dust} 尘 · 综合出橙率：{leg_rate:.1f}%",
    ]
    recent_pities = sorted(
        profile.pity_by_set.items(),
        key=lambda kv: (-kv[1].total_opened, kv[0]),
    )[:4]
    if recent_pities:
        lines.append("主要系列保底进度：")
        for key, state in recent_pities:
            is_gold = key.startswith("GOLD:")
            code = key[5:] if is_gold else key
            _, name = SET_INFO.get(code, (None, code))
            tag = f"{name}（金包）" if is_gold else name
            lines.append(f"• {tag}：{format_pity_hint(state, is_gold)}")
    return "\n".join(lines)
