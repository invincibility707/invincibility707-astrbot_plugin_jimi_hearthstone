import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .deck_names import CLASSES
from .hearthstone_data import Card, name_key

GUESS_POOLS = ("热门", "标准", "狂野", "传说", "全卡池")
POOL_ALIASES = {
    "热门": "热门",
    "默认": "热门",
    "经典": "热门",
    "标准": "标准",
    "狂野": "狂野",
    "传说": "传说",
    "橙卡": "传说",
    "全卡池": "全卡池",
    "全卡": "全卡池",
    "全部": "全卡池",
    "地狱": "全卡池",
}
VISUAL_MODES = ("crop", "mosaic", "silhouette")
VISUAL_MODE_NAMES = {
    "crop": "局部裁剪",
    "mosaic": "像素马赛克",
    "silhouette": "剪影化",
}
VISUAL_MODE_ALIASES = {
    "随机": None,
    "裁剪": "crop",
    "局部": "crop",
    "局部裁剪": "crop",
    "残图": "crop",
    "马赛克": "mosaic",
    "像素": "mosaic",
    "像素马赛克": "mosaic",
    "剪影": "silhouette",
    "剪影化": "silhouette",
    "黑影": "silhouette",
}
HELP_WORDS = {"帮助", "help", "-h", "--help", "?", "？"}
POINTS_BY_STAGE = (4, 3, 2, 1)

PLAYABLE_TYPES = {"MINION", "SPELL", "WEAPON", "LOCATION", "HERO"}
EXCLUDED_GUESS_SETS = {"HERO_SKINS", "CORE_HIDDEN", "VANILLA"}
STANDARD_SETS = {
    "CORE",
    "EVENT",
    "EMERALD_DREAM",
    "THE_LOST_CITY",
    "TIME_TRAVEL",
    "CATACLYSM",
    "ESCAPEFROM_VIOLET_HOLD",
    "BE",
}

SET_INFO: Dict[str, Tuple[Optional[int], str]] = {
    "EXPERT1": (2014, "经典系列"),
    "LEGACY": (2014, "怀旧系列"),
    "NAXX": (2014, "纳克萨玛斯的诅咒"),
    "GVG": (2014, "地精大战侏儒"),
    "BRM": (2015, "黑石山的火焰"),
    "TGT": (2015, "冠军的试炼"),
    "LOE": (2015, "探险者协会"),
    "OG": (2016, "上古之神的低语"),
    "KARA": (2016, "卡拉赞之夜"),
    "GANGS": (2016, "龙争虎斗加基森"),
    "UNGORO": (2017, "勇闯安戈洛"),
    "ICECROWN": (2017, "冰封王座的骑士"),
    "LOOTAPALOOZA": (2017, "狗头人与地下世界"),
    "GILNEAS": (2018, "女巫森林"),
    "BOOMSDAY": (2018, "砰砰计划"),
    "TROLL": (2018, "拉斯塔哈的大乱斗"),
    "DALARAN": (2019, "暗影崛起"),
    "ULDUM": (2019, "奥丹姆奇兵"),
    "DRAGONS": (2019, "巨龙降临"),
    "YEAR_OF_THE_DRAGON": (2020, "迦拉克隆的觉醒"),
    "DEMON_HUNTER_INITIATE": (2020, "恶魔猎手新兵"),
    "BLACK_TEMPLE": (2020, "外域的灰烬"),
    "SCHOLOMANCE": (2020, "通灵学园"),
    "DARKMOON_FAIRE": (2020, "疯狂的暗月马戏团"),
    "THE_BARRENS": (2021, "贫瘠之地的锤炼"),
    "STORMWIND": (2021, "暴风城下的集结"),
    "ALTERAC_VALLEY": (2021, "奥特兰克的决裂"),
    "THE_SUNKEN_CITY": (2022, "探寻沉没之城"),
    "REVENDRETH": (2022, "纳斯利亚堡的悬案"),
    "PATH_OF_ARTHAS": (2022, "阿尔萨斯之路"),
    "RETURN_OF_THE_LICH_KING": (2022, "巫妖王的进军"),
    "BATTLE_OF_THE_BANDS": (2023, "传奇音乐节"),
    "TITANS": (2023, "泰坦诸神"),
    "WONDERS": (2023, "时光之穴"),
    "WILD_WEST": (2023, "决战荒芜之地"),
    "WHIZBANGS_WORKSHOP": (2024, "威兹班的工坊"),
    "ISLAND_VACATION": (2024, "胜地历险记"),
    "SPACE": (2024, "深暗领域"),
    "EMERALD_DREAM": (2025, "漫游翡翠梦境"),
    "THE_LOST_CITY": (2025, "安戈洛龟途"),
    "TIME_TRAVEL": (2025, "穿越时间流"),
    "CATACLYSM": (2026, "大地的裂变"),
    "ESCAPEFROM_VIOLET_HOLD": (2026, "逃离紫罗兰监狱"),
    "BE": (2026, "黑暗帝国的统治"),
    "CORE": (None, "核心系列"),
    "EVENT": (None, "活动系列"),
}

RARITY_NAMES = {
    "FREE": "免费",
    "COMMON": "普通",
    "RARE": "稀有",
    "EPIC": "史诗",
    "LEGENDARY": "传说",
}
TYPE_NAMES = {
    "MINION": "随从",
    "SPELL": "法术",
    "WEAPON": "武器",
    "LOCATION": "地标",
    "HERO": "英雄牌",
}
RACE_NAMES = {
    "BEAST": "野兽",
    "DEMON": "恶魔",
    "DRAGON": "龙",
    "DRAENEI": "德莱尼",
    "ELEMENTAL": "元素",
    "MECHANICAL": "机械",
    "MURLOC": "鱼人",
    "NAGA": "纳迦",
    "PIRATE": "海盗",
    "QUILBOAR": "野猪人",
    "TOTEM": "图腾",
    "UNDEAD": "亡灵",
    "ALL": "全部种族",
}
SPELL_SCHOOL_NAMES = {
    "ARCANE": "奥术",
    "FEL": "邪能",
    "FIRE": "火焰",
    "FROST": "冰霜",
    "HOLY": "神圣",
    "NATURE": "自然",
    "SHADOW": "暗影",
}
MECHANIC_NAMES = {
    "BATTLECRY": "战吼",
    "DEATHRATTLE": "亡语",
    "TAUNT": "嘲讽",
    "CHARGE": "冲锋",
    "RUSH": "突袭",
    "DIVINE_SHIELD": "圣盾",
    "LIFESTEAL": "吸血",
    "REBORN": "复生",
    "STEALTH": "潜行",
    "WINDFURY": "风怒",
    "POISONOUS": "剧毒",
    "SECRET": "奥秘",
    "DISCOVER": "发现",
    "COMBO": "连击",
    "OVERLOAD": "过载",
    "OUTCAST": "流放",
    "TRADEABLE": "可交易",
    "FORGE": "锻造",
    "TITAN": "泰坦",
    "FINALE": "压轴",
    "MINIATURIZE": "微缩",
    "EXCAVATE": "发掘",
    "ELUSIVE": "扰魔",
    "FREEZE": "冻结",
    "SILENCE": "沉默",
    "ECHO": "回响",
    "MAGNETIC": "磁力",
    "CHOOSE_ONE": "抉择",
    "CORRUPT": "腐蚀",
    "FRENZY": "暴怒",
    "INFUSE": "注能",
    "COLOSSAL": "巨型",
    "DREDGE": "探底",
    "SPELLBURST": "法术迸发",
    "OVERHEAL": "过量治疗",
    "QUICKDRAW": "快枪",
    "STARSHIP_PIECE": "星舰组件",
    "DARK_GIFT": "黑暗礼物",
    "IMBUE": "灌注",
}

# Curated unambiguous Hearthstone Chinese nicknames -> canonical card name.
_RAW_NICKNAMES: Dict[str, str] = {
    "火车王": "火车王里诺艾",
    "大螺丝": "炎魔之王拉格纳罗斯",
    "螺丝": "炎魔之王拉格纳罗斯",
    "姐夫": "了不起的杰弗里斯",
    "杰弗里斯": "了不起的杰弗里斯",
    "希尔瓦娜斯": "希尔瓦娜斯·风行者",
    "女王": "希尔瓦娜斯·风行者",
    "大王": "加拉克苏斯大王",
    "红龙": "阿莱克丝塔萨",
    "蓝龙": "玛里苟斯",
    "大表哥": "死亡之翼",
    "老佛爷": "提里奥·弗丁",
    "佛丁": "提里奥·弗丁",
    "吼爹": "格罗玛什·地狱咆哮",
    "老吼": "格罗玛什·地狱咆哮",
    "大范": "艾德温·范克里夫",
    "范克里夫": "艾德温·范克里夫",
    "铜须": "布莱恩·铜须",
    "大帝": "索瑞森大帝",
    "雷诺": "雷诺·杰克逊",
    "神雷诺": "孤胆游侠雷诺",
    "帕奇斯": "海盗帕奇斯",
    "沙德沃克": "沙德沃克",
    "傻龙": "尤格-萨隆，希望的终结",
    "导演": "尤格-萨隆，希望的终结",
    "安东尼": "大法师安东尼达斯",
    "血法": "血法师萨尔诺斯",
    "暗影安度因": "暗影收割者安度因",
    "冰风雪人": "冰风雪人",
    "塔斯订购": "森金持盾卫士",
    "末日": "末日预言者",
    "脏鼠": "卑劣的脏鼠",
    "吃手手": "吞噬者穆坦努斯",
    "换手手": "癫狂公爵西塔尔",
    "西塔尔": "癫狂公爵西塔尔",
    "芬利": "芬利·莫格顿爵士",
    "奥丁": "首席管理官奥丁",
    "雷纳索尔": "雷纳索尔王子",
    "牛头人酋长": "乐队经理精英牛头人酋长",
    "etc": "乐队经理精英牛头人酋长",
    "托瓦格尔": "托瓦格尔国王",
    "老狐狸": "老狐狸马林",
    "拉法姆": "虚灵大盗拉法姆",
    "威兹班": "神奇的威兹班",
    "魔块": "食肉魔块",
    "空灵": "空灵召唤者",
    "二王": "玛尔加尼斯",
    "939": "虚空领主",
    "小软": "酸性沼泽软泥怪",
    "大软": "哈里森·琼斯",
    "塞布": "洛欧塞布",
    "淤泥": "淤泥喷射者",
    "董大师": "淤泥喷射者",
    "老司机": "老式治疗机器人",
    "科学家": "疯狂的科学家",
    "奥秘吞噬者": "奥秘吞噬者",
    "照明弹": "照明弹",
    "炎爆": "炎爆术",
    "冰箱": "寒冰屏障",
    "乱斗": "绝命乱斗",
    "扭曲虚空": "扭曲虚空",
    "亵渎": "亵渎",
}
NICKNAME_TO_CANONICAL: Dict[str, str] = {
    name_key(alias): name_key(target) for alias, target in _RAW_NICKNAMES.items()
}

_GUESS_PREFIX_RE = re.compile(r"^(?:我?猜|答案)(?:\s+|[:：]\s*)(.+)$")
_TAG_RE = re.compile(r"<[^>]+>")
_THINK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_URL_RE = re.compile(r"https?://", re.IGNORECASE)
_SEPARATOR_RE = re.compile(r"[，,·•：:—\-]")
_NON_HAN_ALNUM_RE = re.compile(r"[^0-9A-Za-z\u3400-\u9fff]")


@dataclass(frozen=True)
class GuessStartOptions:
    pool: str
    visual_mode: Optional[str] = None


@dataclass(frozen=True)
class GuessCatalogIndex:
    cards_by_key: Dict[str, Card]
    standard_keys: Set[str]
    unique_prefixes: Dict[str, str]
    en_key_to_dbf: Dict[str, int]
    dbf_to_en_name: Dict[int, str]


def guess_usage(default_pool: str) -> str:
    return (
        "/猜卡 [卡池] [视觉模式]（参数可自由组合，顺序不限）\n"
        "卡池：热门、标准、狂野、传说、全卡池\n"
        "视觉模式：随机、裁剪、马赛克、剪影\n"
        f"默认卡池：{default_pool}，默认随机选择视觉模式。\n"
        "对局指令：/猜卡提示、/不猜了、/猜卡榜\n"
        "例如：/猜卡、/猜卡 裁剪、/猜卡 狂野 剪影、/猜卡 传说 马赛克"
    )


def parse_guess_start_args(
    args: Sequence[str], default_pool: str
) -> Tuple[Optional[GuessStartOptions], Optional[str]]:
    usage = guess_usage(default_pool)
    if len(args) > 2:
        return None, usage

    pool: Optional[str] = None
    visual_mode: Optional[str] = None
    explicit_visual = False

    for raw in args:
        token = raw.strip()
        lowered = token.casefold()
        if lowered in HELP_WORDS:
            return None, usage
        if lowered in POOL_ALIASES:
            if pool is not None:
                return None, f"卡池参数重复或冲突。\n{usage}"
            pool = POOL_ALIASES[lowered]
            continue
        if lowered in VISUAL_MODE_ALIASES:
            if explicit_visual:
                return None, f"视觉模式参数重复或冲突。\n{usage}"
            explicit_visual = True
            visual_mode = VISUAL_MODE_ALIASES[lowered]
            continue
        return None, f"无法识别的选项「{token}」。\n{usage}"

    return GuessStartOptions(pool=pool or default_pool, visual_mode=visual_mode), None


def _original_set_priority(card: Card) -> Tuple[int, str]:
    priorities = {
        "LEGACY": 1,
        "CORE": 2,
        "EVENT": 2,
        "WONDERS": 3,
        "VANILLA": 4,
        "CORE_HIDDEN": 5,
    }
    return priorities.get(card.card_set, 0), card.id


def build_guess_catalog_index(
    zh_catalog: Dict[int, Card], en_catalog: Optional[Dict[int, Card]] = None
) -> GuessCatalogIndex:
    standard_keys: Set[str] = set()
    cards_by_key: Dict[str, Card] = {}

    for card in zh_catalog.values():
        if not card.collectible or card.card_type not in PLAYABLE_TYPES:
            continue
        key = name_key(card.name)
        if not key:
            continue
        if card.card_set in STANDARD_SETS:
            standard_keys.add(key)
        if card.card_set in EXCLUDED_GUESS_SETS:
            continue
        previous = cards_by_key.get(key)
        if previous is None or _original_set_priority(card) < _original_set_priority(
            previous
        ):
            cards_by_key[key] = card

    prefix_owners: Dict[str, Set[str]] = {}
    for key, card in cards_by_key.items():
        if _SEPARATOR_RE.search(card.name):
            head = _SEPARATOR_RE.split(card.name, maxsplit=1)[0].strip()
            head_key = name_key(head)
            if len(head_key) >= 3 and head_key != key:
                prefix_owners.setdefault(head_key, set()).add(key)
    unique_prefixes = {
        prefix: next(iter(owners))
        for prefix, owners in prefix_owners.items()
        if len(owners) == 1 and prefix not in cards_by_key
    }

    en_key_to_dbf: Dict[str, int] = {}
    dbf_to_en_name: Dict[int, str] = {}
    if en_catalog:
        for dbf_id, card in en_catalog.items():
            if not card.collectible or card.card_type not in PLAYABLE_TYPES:
                continue
            dbf_to_en_name[dbf_id] = card.name
            en_k = name_key(card.name)
            if en_k and en_k not in en_key_to_dbf:
                en_key_to_dbf[en_k] = dbf_id

    return GuessCatalogIndex(
        cards_by_key=cards_by_key,
        standard_keys=standard_keys,
        unique_prefixes=unique_prefixes,
        en_key_to_dbf=en_key_to_dbf,
        dbf_to_en_name=dbf_to_en_name,
    )


def select_guess_pool(index: GuessCatalogIndex, pool_mode: str) -> List[Card]:
    result: List[Card] = []
    for key, card in index.cards_by_key.items():
        in_standard = key in index.standard_keys
        if pool_mode == "标准":
            if in_standard:
                result.append(card)
        elif pool_mode == "狂野":
            if not in_standard:
                result.append(card)
        elif pool_mode == "传说":
            if card.rarity == "LEGENDARY":
                result.append(card)
        elif pool_mode == "全卡池":
            result.append(card)
        else:
            # 热门：标准全卡 + 狂野传说 + 经典/怀旧热门卡
            if (
                in_standard
                or card.rarity == "LEGENDARY"
                or card.card_set in {"EXPERT1", "LEGACY"}
            ):
                result.append(card)
    return result


def strip_guess_prefix(raw_text: str) -> Tuple[str, bool]:
    text = raw_text.strip()
    match = _GUESS_PREFIX_RE.fullmatch(text)
    if match:
        return match.group(1).strip(), True
    return text, False


def is_correct_guess(
    raw_text: str,
    target_card: Card,
    english_name: str,
    unique_prefixes: Dict[str, str],
) -> bool:
    cleaned, _ = strip_guess_prefix(raw_text)
    if not cleaned or len(cleaned) > 40:
        return False
    guess_key = name_key(cleaned)
    if not guess_key:
        return False

    target_key = name_key(target_card.name)
    if guess_key == target_key:
        return True
    if english_name and guess_key == name_key(english_name):
        return True
    if NICKNAME_TO_CANONICAL.get(guess_key) == target_key:
        return True
    if unique_prefixes.get(guess_key) == target_key:
        return True
    return False


def is_valid_guess_attempt(raw_text: str, index: GuessCatalogIndex) -> bool:
    text = raw_text.strip()
    if not text or len(text) > 36:
        return False
    if text[0] in ("/", "!", "！", "\\"):
        return False
    if _URL_RE.search(text):
        return False

    cleaned, has_prefix = strip_guess_prefix(text)
    guess_key = name_key(cleaned)
    if not guess_key:
        return False
    if has_prefix:
        return len(guess_key) <= 24
    return (
        guess_key in index.cards_by_key
        or guess_key in index.en_key_to_dbf
        or guess_key in NICKNAME_TO_CANONICAL
        or guess_key in index.unique_prefixes
    )


def format_card_classes(card: Card) -> str:
    if card.classes:
        names = [CLASSES.get(c, c) for c in card.classes]
        return "/".join(names)
    if card.card_class == "NEUTRAL":
        return "中立"
    return CLASSES.get(card.card_class, "中立")


def build_clue_1(card: Card, in_standard: bool) -> str:
    year, set_name = SET_INFO.get(card.card_set, (None, card.card_set or "未知系列"))
    if year is not None:
        era = f"{year} 年 · 《{set_name}》"
    else:
        era = f"《{set_name}》"
    if in_standard and (year is None or year < 2025):
        era += "（当前标准可用）"

    tags = [
        format_card_classes(card),
        RARITY_NAMES.get(card.rarity, card.rarity or "未知稀有度"),
        f"{card.cost} 费" if card.cost is not None else "未知法力值",
        TYPE_NAMES.get(card.card_type, card.card_type),
    ]
    if card.races:
        race_text = "/".join(RACE_NAMES.get(r, r) for r in card.races)
        tags.append(race_text)
    if card.spell_school:
        tags.append(f"{SPELL_SCHOOL_NAMES.get(card.spell_school, card.spell_school)}派系")
    return f"年代与系列：{era}\n卡牌标签：{' · '.join(tags)}"


def _mask_card_name(text: str, card_name: str) -> str:
    if not text:
        return ""
    clean = " ".join(_TAG_RE.sub("", text).replace("$", "").replace("#", "").split())
    if not clean:
        return ""
    fragments = [card_name]
    if _SEPARATOR_RE.search(card_name):
        for part in _SEPARATOR_RE.split(card_name):
            part = part.strip()
            if len(part) >= 2:
                fragments.append(part)
    masked = clean
    for frag in sorted(set(fragments), key=len, reverse=True):
        if frag:
            masked = masked.replace(frag, "「某卡」")
    return masked


def build_local_riddle(card: Card) -> str:
    flavor = _mask_card_name(card.flavor, card.name)
    if flavor and len(flavor) >= 6:
        if len(flavor) > 68:
            flavor = flavor[:67] + "…"
        return f"「{flavor}」"

    text = _mask_card_name(card.text, card.name)
    if text:
        if len(text) > 56:
            text = text[:55] + "…"
        return f"效果片段：{text}"

    role = TYPE_NAMES.get(card.card_type, "卡牌")
    cls_name = format_card_classes(card)
    return f"一张来自{cls_name}阵营的经典{role}，靠画风与气场就能认出它。"


def build_clue_2(card: Card, llm_riddle: Optional[str]) -> str:
    riddle = llm_riddle or build_local_riddle(card)
    traits = []
    if card.card_type == "MINION" and card.attack is not None and card.health is not None:
        traits.append(f"身材 {card.attack}/{card.health}")
    elif card.card_type == "WEAPON" and card.attack is not None and card.durability is not None:
        traits.append(f"属性 {card.attack}/{card.durability}")
    elif card.card_type == "LOCATION" and card.health is not None:
        traits.append(f"耐久 {card.health}")
    elif card.card_type == "HERO" and card.armor is not None:
        traits.append(f"护甲 +{card.armor}")

    mech_names = [
        MECHANIC_NAMES[m] for m in card.mechanics if m in MECHANIC_NAMES
    ]
    if mech_names:
        traits.append("关键词：" + "、".join(mech_names[:4]))

    lines = [f"抽象谜面：{riddle}"]
    if traits:
        lines.append("特征补充：" + " · ".join(traits))
    return "\n".join(lines)


def build_clue_3(card: Card) -> str:
    core_chars = _NON_HAN_ALNUM_RE.sub("", card.name)
    length = len(core_chars) or len(card.name)
    seps = sorted({m.group(0) for m in _SEPARATOR_RE.finditer(card.name)})
    if seps:
        sep_text = "、".join(f"「{s}」" for s in seps)
        return f"名称提示：卡名共 {length} 个字/字符，含 {sep_text} 分隔，已解锁高清晰残图！"
    return f"名称提示：卡名共 {length} 个字/字符，已解锁高清晰残图！"


def build_llm_riddle_prompts(card: Card, in_standard: bool) -> Tuple[str, str]:
    year, set_name = SET_INFO.get(card.card_set, (None, card.card_set or ""))
    clean_text = " ".join(_TAG_RE.sub("", card.text).split())
    clean_flavor = " ".join(_TAG_RE.sub("", card.flavor).split())
    mech_names = "、".join(
        MECHANIC_NAMES[m] for m in card.mechanics if m in MECHANIC_NAMES
    )
    system_prompt = (
        "你是炉石传说资深老玩家，负责给「猜卡」游戏写一句简短幽默的抽象谜面。"
        "要求：\n"
        "1. 只输出一句话（15~42个中文字），不要任何前缀、解释或引号；\n"
        "2. 严禁出现卡牌原名、卡名中的连续字词或英文原名；\n"
        "3. 可以用老玩家梗、画面意象、定位或机制隐喻，让人会心一笑但不过于直白。"
    )
    user_prompt = (
        f"目标卡牌：{card.name}\n"
        f"阵营：{format_card_classes(card)} | 类型：{TYPE_NAMES.get(card.card_type, card.card_type)} | "
        f"稀有度：{RARITY_NAMES.get(card.rarity, card.rarity)} | 费用：{card.cost}\n"
        f"系列：{year or ''} {set_name}{'（标准可用）' if in_standard else ''}\n"
        f"关键词：{mech_names or '无'}\n"
        f"效果：{clean_text or '无'}\n"
        f"趣闻：{clean_flavor or '无'}\n"
        "请生成一句抽象谜面："
    )
    return system_prompt, user_prompt


def sanitize_llm_riddle(
    raw_output: str, card: Card, english_name: str = ""
) -> Optional[str]:
    if not raw_output:
        return None
    cleaned = _THINK_RE.sub("", raw_output).strip()
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if not lines:
        return None
    line = lines[0]
    line = re.sub(r"^(?:谜面|抽象谜面|提示)\s*[:：]\s*", "", line)
    line = line.strip(" \"'“”‘’`*")
    if not 6 <= len(line) <= 90:
        return None

    lowered = name_key(line)
    target_key = name_key(card.name)
    if target_key and target_key in lowered:
        return None
    if english_name:
        en_key = name_key(english_name)
        if len(en_key) >= 4 and en_key in lowered:
            return None
    if _SEPARATOR_RE.search(card.name):
        for part in _SEPARATOR_RE.split(card.name):
            part_key = name_key(part)
            if len(part_key) >= 3 and part_key in lowered:
                return None
    return line


def extract_llm_text(response: object) -> str:
    if response is None:
        return ""
    for attr in ("completion_text", "text", "content"):
        value = getattr(response, attr, None)
        if isinstance(value, str) and value.strip():
            return value
    result_chain = getattr(response, "result_chain", None)
    get_plain = getattr(result_chain, "get_plain_text", None)
    if callable(get_plain):
        plain = get_plain()
        if isinstance(plain, str) and plain.strip():
            return plain
    return ""
