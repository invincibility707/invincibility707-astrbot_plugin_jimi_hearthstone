import random
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .diy_render import DiyCardSpec
from .guess_card import (
    EXCLUDED_GUESS_SETS,
    PLAYABLE_TYPES,
    RACE_NAMES,
    SET_INFO,
)
from .hearthstone_data import Card
from .llm_helper import call_llm_json

_BOLD_OPEN_RE = re.compile(r"<b>", re.IGNORECASE)
_BOLD_CLOSE_RE = re.compile(r"</b>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_NUM_RE = re.compile(r"\d+")

# Skip ultra-famous basic cards that every player recognizes immediately.
_TOO_FAMOUS_NAMES = {
    "火球术",
    "寒冰箭",
    "变形术",
    "冰风雪人",
    "森金持盾卫士",
    "工程师学徒",
    "火车王里诺艾",
    "炎魔之王拉格纳罗斯",
    "雷诺·杰克逊",
    "了不起的杰弗里斯",
    "绝命乱斗",
    "奉献",
    "闪电风暴",
    "背刺",
    "暗言术：痛",
    "暗言术：灭",
}

TRUE_VOTES = {"真", "真的", "真卡", "是真", "保真", "真的吧", "t", "true", "1"}
FALSE_VOTES = {"假", "假的", "假卡", "是假", "一眼假", "编的", "假的吧", "f", "false", "0"}


@dataclass(frozen=True)
class TrueFalseChallenge:
    is_real: bool
    display_spec: DiyCardSpec
    source_card: Card
    explanation: str


def parse_tf_vote(raw_text: str) -> Optional[bool]:
    text = raw_text.strip()
    if not text or len(text) > 10:
        return None
    low = text.casefold().strip("！!。.~？?")
    if low in TRUE_VOTES:
        return True
    if low in FALSE_VOTES:
        return False
    return None


def _card_rich_text(card: Card) -> str:
    raw = card.text or ""
    raw = _BOLD_OPEN_RE.sub("**", raw)
    raw = _BOLD_CLOSE_RE.sub("**", raw)
    raw = _TAG_RE.sub("", raw).replace("$", "").replace("#", "")
    return " ".join(raw.split())


_SPELL_SCHOOL_NAMES = {
    "ARCANE": "奥术",
    "FIRE": "火焰",
    "FROST": "冰霜",
    "NATURE": "自然",
    "HOLY": "神圣",
    "SHADOW": "暗影",
    "FEL": "邪能",
}


def card_to_diy_spec(card: Card) -> DiyCardSpec:
    if card.card_type == "SPELL":
        race = _SPELL_SCHOOL_NAMES.get(card.spell_school, "")
    else:
        race = RACE_NAMES.get(card.races[0], "") if card.races else ""
    stat_hp = (
        card.health
        if card.card_type in {"MINION", "LOCATION"}
        else (card.durability if card.durability is not None else card.health)
        if card.card_type == "WEAPON"
        else card.armor
        if card.card_type == "HERO"
        else None
    )
    return DiyCardSpec(
        name=card.name,
        card_class=card.card_class or "NEUTRAL",
        card_type=card.card_type,
        rarity=card.rarity if card.rarity in {"FREE", "COMMON", "RARE", "EPIC", "LEGENDARY"} else "COMMON",
        cost=card.cost if card.cost is not None else 0,
        attack=card.attack if card.card_type in {"MINION", "WEAPON"} else None,
        health=stat_hp,
        race=race,
        text=_card_rich_text(card) or "（无特殊效果）",
        flavor="",
    )


def select_obscure_candidates(catalog: Dict[int, Card]) -> List[Card]:
    seen = set()
    candidates: List[Card] = []
    for card in catalog.values():
        if (
            not card.collectible
            or card.card_type not in PLAYABLE_TYPES
            or card.card_set in EXCLUDED_GUESS_SETS
            or card.name in _TOO_FAMOUS_NAMES
            or card.name in seen
        ):
            continue
        clean = _TAG_RE.sub("", card.text or "").strip()
        if len(clean) < 10:
            continue
        seen.add(card.name)
        candidates.append(card)
    return candidates


def _rule_tamper_card(card: Card, rng: random.Random) -> Tuple[DiyCardSpec, str]:
    base = card_to_diy_spec(card)
    tweaks = []

    # Prefer subtle plausible tampering: swap/shift cost or stats or tweak a number in text.
    if base.card_type == "MINION" and base.attack is not None and base.health is not None and rng.random() < 0.55:
        delta_cost = rng.choice([-1, 1]) if base.cost >= 2 else 1
        new_cost = min(max(base.cost + delta_cost, 0), 12)
        delta_atk = rng.choice([-1, 1, 2])
        new_atk = max(0, base.attack + delta_atk)
        tweaks.append(
            f"原卡为 {base.cost} 费 {base.attack}/{base.health}，本题悄悄改成了 {new_cost} 费 {new_atk}/{base.health}"
        )
        return (
            DiyCardSpec(
                name=base.name,
                card_class=base.card_class,
                card_type=base.card_type,
                rarity=base.rarity,
                cost=new_cost,
                attack=new_atk,
                health=base.health,
                race=base.race,
                text=base.text,
            ),
            "；".join(tweaks),
        )

    nums = list(_NUM_RE.finditer(base.text))
    if nums and rng.random() < 0.7:
        m = rng.choice(nums)
        old_val = int(m.group(0))
        new_val = old_val + rng.choice([1, 2]) if old_val <= 1 else max(1, old_val + rng.choice([-1, 1, 2]))
        new_text = base.text[: m.start()] + str(new_val) + base.text[m.end() :]
        return (
            DiyCardSpec(
                name=base.name,
                card_class=base.card_class,
                card_type=base.card_type,
                rarity=base.rarity,
                cost=base.cost,
                attack=base.attack,
                health=base.health,
                race=base.race,
                text=new_text,
            ),
            f"原卡效果中的数字「{old_val}」被偷偷篡改成了「{new_val}」",
        )

    swaps = [
        ("战吼", "亡语"),
        ("亡语", "战吼"),
        ("嘲讽", "突袭"),
        ("圣盾", "吸血"),
        ("发现", "随机获取"),
        ("敌方", "所有"),
    ]
    for old, new in swaps:
        if old in base.text:
            return (
                DiyCardSpec(
                    name=base.name,
                    card_class=base.card_class,
                    card_type=base.card_type,
                    rarity=base.rarity,
                    cost=base.cost,
                    attack=base.attack,
                    health=base.health,
                    race=base.race,
                    text=base.text.replace(old, new, 1),
                ),
                f"原卡效果中的「{old}」被调包成了「{new}」",
            )

    new_cost = base.cost + 1 if base.cost < 10 else max(1, base.cost - 1)
    return (
        DiyCardSpec(
            name=base.name,
            card_class=base.card_class,
            card_type=base.card_type,
            rarity=base.rarity,
            cost=new_cost,
            attack=base.attack,
            health=base.health,
            race=base.race,
            text=base.text,
        ),
        f"原卡法力值消耗为 {base.cost} 费，本题篡改为 {new_cost} 费",
    )


async def generate_true_false_challenge(
    context: object,
    umo: str,
    source_card: Card,
    *,
    is_real: bool,
    rng: Optional[random.Random] = None,
) -> TrueFalseChallenge:
    r = rng or random.Random()
    year, set_name = SET_INFO.get(source_card.card_set, (None, source_card.card_set))
    era = f"{year} 年《{set_name}》" if year else f"《{set_name}》"

    if is_real:
        return TrueFalseChallenge(
            is_real=True,
            display_spec=card_to_diy_spec(source_card),
            source_card=source_card,
            explanation=f"这是货真价实的炉石卡牌！出自 {era}。",
        )

    # Fake card: try LLM subtle tamper or fabrication first, fall back cleanly to deterministic tampering.
    base = card_to_diy_spec(source_card)
    mode = r.choice(["tamper", "fabricate"])
    sys_prompt = (
        "你是《炉石传说》「真假炉石卡」出题官，专门专治老玩家自信。\n"
        "请根据提供的真实卡牌，制作一张高度以假乱真的假卡 JSON：\n"
        "- 若模式为 tamper：保留原卡名与职业，对费用/身材或关键效果做 1~2 处隐蔽且像暴雪风格的篡改；\n"
        "- 若模式为 fabricate：沿用同一职业与类型，编造一张看似暴雪真的出过的离谱冷门假卡（新卡名+新效果）。\n"
        "只输出合法 JSON："
        '{"name":"卡名","cost":整数,"attack":整数或null,"health":整数或null,'
        '"text":"效果(关键词用**包裹)","explanation":"一句话揭晓造假破绽(<=50字)"}'
    )
    user_prompt = (
        f"造假模式：{mode}\n"
        f"原卡：{base.name} | 职业：{base.card_class} | 类型：{base.card_type} | "
        f"稀有度：{base.rarity} | 费用：{base.cost} | 攻/血：{base.attack}/{base.health}\n"
        f"原效果：{base.text}\n请输出假卡 JSON："
    )
    data = await call_llm_json(
        context,
        umo,
        system_prompt=sys_prompt,
        user_prompt=user_prompt,
        timeout=14.0,
        scene="真假炉石卡",
    )
    if data:
        new_name = str(data.get("name") or base.name).strip()[:18] or base.name
        new_text = str(data.get("text") or "").strip()[:110]
        expl = str(data.get("explanation") or "").strip()[:90]
        new_cost = (
            min(max(int(data["cost"]), 0), 15)
            if type(data.get("cost")) is int
            else base.cost
        )
        new_atk = (
            min(max(int(data["attack"]), 0), 30)
            if base.card_type in {"MINION", "WEAPON"} and type(data.get("attack")) is int
            else base.attack
        )
        new_hp = (
            min(max(int(data["health"]), 1), 30)
            if base.card_type in {"MINION", "WEAPON", "LOCATION", "HERO"}
            and type(data.get("health")) is int
            else base.health
        )
        # Ensure the LLM actually changed something so a fake card is never identical to the real card!
        changed = (
            new_name != base.name
            or new_cost != base.cost
            or new_atk != base.attack
            or new_hp != base.health
            or (new_text and new_text != base.text)
        )
        if changed and new_text:
            fake_spec = DiyCardSpec(
                name=new_name,
                card_class=base.card_class,
                card_type=base.card_type,
                rarity=base.rarity,
                cost=new_cost,
                attack=new_atk,
                health=new_hp,
                race=base.race,
                text=new_text,
            )
            detail = expl or f"该卡为假卡，借用了 {era}《{source_card.name}》的原画与底板。"
            return TrueFalseChallenge(
                is_real=False,
                display_spec=fake_spec,
                source_card=source_card,
                explanation=f"{detail}（原卡：{source_card.name}，{era}）",
            )

    fake_spec, reason = _rule_tamper_card(source_card, r)
    return TrueFalseChallenge(
        is_real=False,
        display_spec=fake_spec,
        source_card=source_card,
        explanation=f"{reason}（真身：{source_card.name}，出自 {era}）。",
    )
