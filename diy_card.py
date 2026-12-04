import random
import re
from typing import Dict, Optional, Tuple

from .deck_names import CLASSES
from .diy_render import DiyCardReview, DiyCardSpec
from .llm_helper import call_llm_json

VALID_CLASSES = set(CLASSES.keys()) | {"NEUTRAL"}
VALID_TYPES = {"MINION", "SPELL", "WEAPON", "LOCATION", "HERO"}
VALID_RARITIES = {"COMMON", "RARE", "EPIC", "LEGENDARY"}

_CN_CLASS_MAP = {v: k for k, v in CLASSES.items()}
_CN_CLASS_MAP.update(
    {
        "中立": "NEUTRAL",
        "死骑": "DEATHKNIGHT",
        "dk": "DEATHKNIGHT",
        "瞎": "DEMONHUNTER",
        "瞎子": "DEMONHUNTER",
        "dh": "DEMONHUNTER",
        "德": "DRUID",
        "猎": "HUNTER",
        "法": "MAGE",
        "骑": "PALADIN",
        "骑士": "PALADIN",
        "牧": "PRIEST",
        "贼": "ROGUE",
        "盗贼": "ROGUE",
        "萨满": "SHAMAN",
        "术": "WARLOCK",
        "战": "WARRIOR",
    }
)
_CN_TYPE_MAP = {
    "随从": "MINION",
    "法术": "SPELL",
    "武器": "WEAPON",
    "地标": "LOCATION",
    "英雄": "HERO",
    "英雄牌": "HERO",
}
_CN_RARITY_MAP = {
    "普通": "COMMON",
    "白": "COMMON",
    "稀有": "RARE",
    "蓝": "RARE",
    "史诗": "EPIC",
    "紫": "EPIC",
    "传说": "LEGENDARY",
    "橙": "LEGENDARY",
}

_COST_RE = re.compile(r"(\d{1,2})\s*费")
_STAT_RE = re.compile(r"(\d{1,2})\s*[/／]\s*(\d{1,2})")


def _clamp_int(value: object, default: int, lo: int, hi: int) -> int:
    if type(value) is int:
        return min(max(value, lo), hi)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return min(max(int(value.strip()), lo), hi)
    return default


def _normalize_class(raw: object) -> str:
    if not isinstance(raw, str):
        return "NEUTRAL"
    t = raw.strip()
    if t.upper() in VALID_CLASSES:
        return t.upper()
    return _CN_CLASS_MAP.get(t.casefold(), _CN_CLASS_MAP.get(t, "NEUTRAL"))


def _normalize_type(raw: object) -> str:
    if not isinstance(raw, str):
        return "MINION"
    t = raw.strip()
    if t.upper() in VALID_TYPES:
        return t.upper()
    return _CN_TYPE_MAP.get(t, "MINION")


def _normalize_rarity(raw: object) -> str:
    if not isinstance(raw, str):
        return "LEGENDARY"
    t = raw.strip()
    if t.upper() in VALID_RARITIES:
        return t.upper()
    return _CN_RARITY_MAP.get(t, "LEGENDARY")


def _spec_from_json(data: Dict[str, object], fallback_name: str) -> DiyCardSpec:
    card_type = _normalize_type(data.get("card_type") or data.get("type"))
    cost = _clamp_int(data.get("cost"), 3, 0, 15)
    attack = _clamp_int(data.get("attack"), 3, 0, 30) if card_type in {"MINION", "WEAPON"} else None
    health = (
        _clamp_int(data.get("health") or data.get("durability") or data.get("armor"), 3, 1, 30)
        if card_type in {"MINION", "WEAPON", "LOCATION", "HERO"}
        else None
    )
    name = str(data.get("name") or fallback_name).strip()[:18] or fallback_name
    text = str(data.get("text") or "").strip()[:120]
    flavor = str(data.get("flavor") or "").strip()[:64]
    race = str(data.get("race") or "").strip()[:8]
    if race in {"无", "None", "null", "-"}:
        race = ""
    return DiyCardSpec(
        name=name,
        card_class=_normalize_class(data.get("card_class") or data.get("class")),
        card_type=card_type,
        rarity=_normalize_rarity(data.get("rarity")),
        cost=cost,
        attack=attack,
        health=health,
        race=race if card_type == "MINION" else "",
        text=text or "**战吼：**在群聊中制造一段令人难忘的节目效果。",
        flavor=flavor or "「炉石传说，赢不赢无所谓，帅就完事了。」",
    )


def _fallback_diy_card(target_name: str, prompt_text: str) -> DiyCardSpec:
    p = prompt_text.strip()
    cost_m = _COST_RE.search(p)
    stat_m = _STAT_RE.search(p)
    cost = min(max(int(cost_m.group(1)), 0), 12) if cost_m else random.randint(2, 6)
    atk = min(max(int(stat_m.group(1)), 0), 15) if stat_m else max(1, cost)
    hp = min(max(int(stat_m.group(2)), 1), 15) if stat_m else max(2, cost + 1)

    cls = "NEUTRAL"
    for cn, code in _CN_CLASS_MAP.items():
        if len(cn) >= 2 and cn in p:
            cls = code
            break
    ctype = "MINION"
    for cn, code in _CN_TYPE_MAP.items():
        if cn in p:
            ctype = code
            break

    short_name = target_name.strip()[:8] or "神秘群友"
    if "伏笔" in p or "错斩" in p:
        name = f"伏笔大师{short_name}"
        text = "**战吼：**发现一张能让你当场错斩的牌，并大喊一声「失误了」。"
        flavor = "这把本来稳赢的，都怪刚才手滑。"
    elif "非酋" in p or "保底" in p or "40尘" in p:
        name = f"保底酋长{short_name}"
        text = "**亡语：**将 40 点奥术之尘洗入你的牌库，下回合必定抽到白卡。"
        flavor = "只要垫得够多，第 40 包总会有光的。"
    elif "欧皇" in p or "神抽" in p or "右手" in p:
        name = f"神抽之王{short_name}"
        text = "**战吼：**直接从牌库顶掏出本回合唯一能斩杀的牌。"
        flavor = "打牌不需要羁绊，只需要右手第一张。"
    elif "摸鱼" in p or "鸽" in p or "熬夜" in p:
        name = f"摸鱼怪{short_name}"
        text = "**潜行**。在你的回合结束时，恢复 2 点摸鱼精力并再水 3 条群消息。"
        flavor = "再打最后一把就睡，这是今晚第六次这么说。"
    else:
        name = f"传奇群友·{short_name}"[:16]
        snippet = p[:36] if p else "在群里疯狂整活"
        text = f"**战吼：**触发专属群梗「{snippet}」，随机造成令人血压飙升的效果。"
        flavor = "牌桌可以输，但气势绝不能输。"

    return DiyCardSpec(
        name=name,
        card_class=cls,
        card_type=ctype,
        rarity="LEGENDARY",
        cost=cost,
        attack=atk if ctype in {"MINION", "WEAPON"} else None,
        health=hp if ctype in {"MINION", "WEAPON", "LOCATION", "HERO"} else None,
        text=text,
        flavor=flavor,
    )


async def generate_diy_card(
    context: object, umo: str, target_name: str, prompt_text: str
) -> Tuple[DiyCardSpec, bool]:
    """Generate a Hearthstone DIY card for a group friend or meme. Returns (spec, used_llm)."""
    sys_prompt = (
        "你是《炉石传说》资深卡牌设计师，擅长把群友特点或群梗做成地道搞笑的炉石卡牌。\n"
        "请只输出一个合法 JSON 对象，字段必须严格如下：\n"
        '{"name":"卡名(<=14字)","card_class":"WARRIOR/MAGE/WARLOCK/DRUID/HUNTER/PALADIN/PRIEST/ROGUE/SHAMAN/DEMONHUNTER/DEATHKNIGHT/NEUTRAL",'
        '"card_type":"MINION/SPELL/WEAPON/LOCATION/HERO","rarity":"COMMON/RARE/EPIC/LEGENDARY",'
        '"cost":数字(0-12),"attack":数字或null,"health":数字或null,"race":"种族中文或空串",'
        '"text":"卡牌效果(关键词用**战吼：**/**亡语：**等包裹,<=60字)","flavor":"灵魂风味文本(<=36字)"}\n'
        "设计要地道、有梗、符合炉石措辞习惯，不要输出任何额外解释。"
    )
    user_prompt = f"目标人物：{target_name}\n群梗/创意描述：{prompt_text}\n请设计这张炉石传说卡牌的 JSON："
    data = await call_llm_json(
        context,
        umo,
        system_prompt=sys_prompt,
        user_prompt=user_prompt,
        timeout=18.0,
        scene="DIY造卡",
    )
    if data:
        return _spec_from_json(data, f"{target_name[:8]}的传说"), True
    return _fallback_diy_card(target_name, prompt_text), False


def _fallback_parse_and_review(raw_desc: str) -> Tuple[DiyCardSpec, DiyCardReview]:
    text = raw_desc.strip()
    cost_m = _COST_RE.search(text)
    stat_m = _STAT_RE.search(text)
    cost = min(max(int(cost_m.group(1)), 0), 12) if cost_m else 3
    atk = min(max(int(stat_m.group(1)), 0), 20) if stat_m else max(1, cost)
    hp = min(max(int(stat_m.group(2)), 1), 20) if stat_m else max(2, cost + 1)

    cls = "NEUTRAL"
    for cn, code in _CN_CLASS_MAP.items():
        if len(cn) >= 2 and cn in text:
            cls = code
            break
    ctype = "MINION"
    for cn, code in _CN_TYPE_MAP.items():
        if cn in text:
            ctype = code
            break
    rarity = "LEGENDARY"
    for cn, code in _CN_RARITY_MAP.items():
        if len(cn) >= 2 and cn in text:
            rarity = code
            break

    # Strip parsed metadata tokens lightly for card text
    body = text[:70]
    name = "群友口胡神卡"
    m_title = re.match(r"^[《「【]([^》」】]{2,14})[》」】]", text)
    if m_title:
        name = m_title.group(1)

    spec = DiyCardSpec(
        name=name,
        card_class=cls,
        card_type=ctype,
        rarity=rarity,
        cost=cost,
        attack=atk if ctype in {"MINION", "WEAPON"} else None,
        health=hp if ctype in {"MINION", "WEAPON", "LOCATION", "HERO"} else None,
        text=body,
        flavor="「设计师：这卡我在厕所花三秒想的。」",
    )

    # Heuristic Hearthstone power budget evaluation
    power = 0.0
    if ctype == "MINION":
        budget = cost * 2 + 1
        power += (atk + hp - budget) * 0.6
    if any(k in text for k in ("抽两张", "抽2张", "抽三张", "抽3张", "抽满")):
        power += 2.2
    if any(k in text for k in ("冲锋", "风怒", "消灭敌方英雄", "直接获胜", "0费", "法力值消耗为0")):
        power += 2.6
    if any(k in text for k in ("战吼", "发现", "吸血", "圣盾", "突袭")):
        power += 0.7
    if any(k in text for k in ("弃掉", "过载", "自我伤害", "无法攻击")):
        power -= 1.0

    if power >= 3.0:
        review = DiyCardReview(
            5,
            "活不过首次热修",
            f"{cost} 费给这身材还带离谱特效？营地全票 5 分，建议直接跳过标准发配狂野小黑屋，上线三天必挨一刀！",
        )
    elif power >= 1.5:
        review = DiyCardReview(
            4,
            "版本核心强卡",
            f"模型明显超标，{cost} 费拍下去对面血压直接飙升，构筑里大概率满编，属于设计师喝多了才能放出来的强度。",
        )
    elif power >= -0.3:
        review = DiyCardReview(
            3,
            "中规中矩凑数卡",
            "模型卡在暴雪标准线上，竞技场能抓，天梯看体系脸色，属于营地预览季大家看完划走的 3 分稳健卡。",
        )
    elif power >= -1.8:
        review = DiyCardReview(
            2,
            "竞技场凑数白板",
            "费用和收益有点对不上号，放进构筑纯属给对手让节奏，大概率只在随机衍生池里客串。",
        )
    else:
        review = DiyCardReview(
            1,
            "经典 1 分打脸预警",
            "这亏模程度连十年前的冰风雪人看了都摇头——不过按照营地传统，打 1 分的卡下个月说不定统治天梯！",
        )
    return spec, review


async def generate_diy_review(
    context: object, umo: str, raw_description: str
) -> Tuple[DiyCardSpec, DiyCardReview, bool]:
    """Parse user DIY card idea into a visual card AND roast/rate it 1~5."""
    sys_prompt = (
        "你是旅法师营地毒舌老哥兼暴雪平衡设计师。群友会口胡一张炉石 DIY 卡牌，请你同时：\n"
        "1. 将其规整为标准炉石卡牌属性用于出图；\n"
        "2. 用犀利幽默的炉石黑话毒舌锐评并打 1~5 分（1分=纯垃圾/经典1分卡，5分=离谱超模活不过热修）。\n"
        "只输出一个合法 JSON 对象：\n"
        '{"name":"卡名(<=14字)","card_class":"WARRIOR/MAGE/.../NEUTRAL","card_type":"MINION/SPELL/WEAPON/LOCATION/HERO",'
        '"rarity":"COMMON/RARE/EPIC/LEGENDARY","cost":数字,"attack":数字或null,"health":数字或null,'
        '"race":"种族中文或空串","text":"规范化效果(关键词用**包裹)","flavor":"搞笑风味文本(<=32字)",'
        '"score":1到5整数,"verdict_tag":"4~8字评语标签如活不过首次热修/经典1分卡","comment":"45~85字毒舌锐评"}'
    )
    user_prompt = f"群友口胡的 DIY 卡：{raw_description}\n请返回出图属性与平衡锐评 JSON："
    data = await call_llm_json(
        context,
        umo,
        system_prompt=sys_prompt,
        user_prompt=user_prompt,
        timeout=18.0,
        scene="DIY评卡",
    )
    if data:
        spec = _spec_from_json(data, "群友 DIY 卡牌")
        score = _clamp_int(data.get("score"), 3, 1, 5)
        tag = str(data.get("verdict_tag") or f"{score} 分卡").strip()[:12]
        comment = str(data.get("comment") or "").strip()[:140]
        if comment:
            return spec, DiyCardReview(score=score, verdict_tag=tag, comment=comment), True
    spec, rev = _fallback_parse_and_review(raw_description)
    return spec, rev, False
