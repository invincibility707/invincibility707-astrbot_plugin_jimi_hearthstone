import re

CLASSES = {
    "DEATHKNIGHT": "死亡骑士",
    "DEMONHUNTER": "恶魔猎手",
    "DRUID": "德鲁伊",
    "HUNTER": "猎人",
    "MAGE": "法师",
    "PALADIN": "圣骑士",
    "PRIEST": "牧师",
    "ROGUE": "潜行者",
    "SHAMAN": "萨满祭司",
    "WARLOCK": "术士",
    "WARRIOR": "战士",
}

_CLASS_SUFFIX = re.compile(
    r"(?:^| )(?P<name>death knight|demon hunter|druid|hunter|mage|paladin|priest|rogue|shaman|warlock|warrior)$"
)
_RANK = re.compile(r"\s+#(\d+)\s+legend\b", re.IGNORECASE)
_UNKNOWN_PLAYER = re.compile(r"^(\s*[-–—]\s*)Unknown\b", re.IGNORECASE)
_SCORE = re.compile(r"\(Score:\s*(\d+\s*[-–]\s*\d+)\)", re.IGNORECASE)
_HAN = re.compile(r"[\u3400-\u9fff]")

# The source names strategies in English. Match multiword terms before single words.
_TERMS = {
    "aggro": "快攻",
    "astral": "星界",
    "attack": "灌注",
    "aura": "光环",
    "aya": "艾雅",
    "beast": "野兽",
    "big": "大哥",
    "big spell": "大法术",
    "blaze": "烈焰",
    "blood": "鲜血",
    "boar": "野猪",
    "broxigar": "布洛克斯加",
    "burn": "直伤",
    "c'thun": "克苏恩",
    "cannoneer": "炮手",
    "casino": "随机",
    "chad": "大哥",
    "champions": "勇士",
    "chef": "主厨",
    "clone": "复制",
    "combo": "组合技",
    "control": "控制",
    "cta": "战斗号角",
    "dead man's hand": "亡者之牌",
    "demon": "恶魔",
    "deios": "戴欧斯",
    "discard": "弃牌",
    "divergence": "分歧",
    "drake": "龙",
    "dragon": "龙",
    "dungar": "杜加尔",
    "egg": "蛋",
    "elise": "伊莉斯",
    "elwynn boar": "艾尔文野猪",
    "etc": "牛头人酋长",
    "e.t.c.": "牛头人酋长",
    "even": "偶数",
    "exodia": "无限",
    "face": "打脸",
    "flamewaker": "火妖",
    "galaxy": "银河",
    "godfrey": "高弗雷",
    "hand buff": "手牌增益",
    "herald": "先驱",
    "highlander": "宇宙",
    "holy": "神圣",
    "hostage": "锁回合",
    "igneous": "熔岩",
    "illusionist": "幻术师",
    "infinity": "无穷",
    "libram": "圣契",
    "lo'gosh": "洛戈什",
    "lpg": "口袋银河",
    "lynessa": "莱妮莎",
    "manastorm": "法力风暴",
    "mech": "机械",
    "mecha'thun": "机械克苏恩",
    "merithra": "麦琳瑟拉",
    "midrange": "中速",
    "mill": "爆牌",
    "miracle": "奇迹",
    "mug": "穆格",
    "mug'zee": "穆格·兹伊",
    "murloc": "鱼人",
    "n'zoth": "恩佐斯",
    "nazmani": "纳兹曼尼",
    "odyn": "奥丁",
    "ohn'ahra": "欧恩哈拉",
    "otk": "组合技",
    "pirate": "海盗",
    "plague": "疫病",
    "pure": "纯净",
    "quest": "任务",
    "questline": "任务线",
    "rafaam": "拉法姆",
    "rainbow": "彩虹",
    "ramp": "跳费",
    "raza": "拉兹",
    "renathal": "雷纳索尔",
    "reno": "宇宙",
    "rock 'n' roll": "摇滚",
    "secret": "奥秘",
    "seed": "任务",
    "shadow": "暗影",
    "shreds": "撕牌",
    "shudderwock": "沙德沃克",
    "sneaky": "潜行",
    "soul": "灵魂",
    "sul'thraze": "苏萨斯",
    "summoner": "召唤",
    "tempo": "节奏",
    "thal'ena": "萨安娜",
    "thief": "偷牌",
    "tick tock": "时光",
    "togwaggle": "托瓦格尔",
    "token": "铺场",
    "treant": "树人",
    "unholy": "邪恶",
    "uub": "双邪单血",
    "velarok": "威拉罗克",
    "void": "虚空",
    "whizbang": "威兹班",
    "yogg": "尤格-萨隆",
    "zee": "兹伊",
    "zoo": "动物园",
}
_TERM = re.compile(
    r"(?:"
    + "|".join(map(re.escape, sorted(_TERMS, key=len, reverse=True)))
    + r")(?= |$)"
)


def _chinese_archetype(name: str, mode: str) -> str:
    if _HAN.search(name) and not re.search(r"[A-Za-z]", name):
        return name

    name = name.casefold().replace("’", "'").replace("‘", "'")
    match = _CLASS_SUFFIX.search(name)
    if match is None:
        return f"{mode}卡组"

    profession = CLASSES[match["name"].replace(" ", "").upper()]
    strategy = name[: match.start()].strip()
    parts = []
    while strategy:
        term = _TERM.match(strategy)
        if term is None:
            return f"{profession}卡组"
        parts.append(_TERMS[term[0]])
        strategy = strategy[term.end() :].lstrip()
    return "".join(parts) + profession if parts else f"{profession}卡组"


def localize_deck_title(title: str, mode: str) -> str:
    rank = _RANK.search(title)
    name = title[: rank.start()] if rank else title
    localized = _chinese_archetype(name, mode)
    if rank is None:
        return localized
    details = _UNKNOWN_PLAYER.sub(r"\1未知玩家", title[rank.end() :])
    details = _SCORE.sub(r"（战绩 \1）", details)
    return f"{localized} · 传说第 {rank[1]} 名{details}"
