from collections import Counter
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .deck_names import CLASSES
from .guess_card import TYPE_NAMES
from .hearthstone_data import Card, Deck
from .llm_helper import call_llm_text

CRAFT_DUST = {
    "FREE": 0,
    "COMMON": 40,
    "RARE": 100,
    "EPIC": 400,
    "LEGENDARY": 1600,
}

# Notable tech & greedy signature cards detected deterministically by exact Chinese name.
TECH_CARD_LABELS: Dict[str, str] = {
    "卑劣的脏鼠": "脏鼠",
    "锈烂蝰蛇": "蛇软",
    "酸性沼泽软泥怪": "小软",
    "哈里森·琼斯": "大软",
    "癫狂公爵西塔尔": "换手公爵",
    "吞噬者穆坦努斯": "吃手手",
    "洛欧塞布": "塞布",
    "异教低阶牧师": "小塞布",
    "锋鳞": "锋鳞",
    "蒸气清洁器": "蒸气清洁器",
    "掩息海星": "海星沉默",
    "冰川裂片": "冰片",
    "奥秘吞噬者": "奥秘吞噬者",
    "照明弹": "照明弹",
    "拆迁修理工": "拆地标",
    "雷诺·杰克逊": "老雷诺",
    "孤胆游侠雷诺": "神雷诺",
    "乐队经理精英牛头人酋长": "牛头人备牌",
    "奇利亚斯豪华版3000型": "模块奇利亚斯",
    "雷纳索尔王子": "40王子",
    "尤格-萨隆，希望的终结": "老傻龙",
    "古神主谋尤格-萨隆": "新傻龙",
    "脱困古神尤格-萨隆": "泰坦傻龙",
    "灰烬元素": "灰烬元素",
    "海关执法者": "海关执法者",
    "灵魂剥离": "灵魂剥离",
    "托尼，海盗之王": "海盗托尼",
}


@dataclass(frozen=True)
class DeckAudit:
    title: str
    deck_format: str
    hero_class_name: str
    main_count: int
    sideboard_count: int
    main_dust: int
    sideboard_dust: int
    total_dust: int
    avg_cost: float
    curve: Tuple[Tuple[str, int], ...]
    type_summary: str
    legendary_count: int
    epic_count: int
    is_highlander: bool
    is_renathal: bool
    tech_cards: Tuple[str, ...]
    high_cost_cards: Tuple[str, ...]
    card_lines: Tuple[str, ...]


def _card_craft_dust(card: Optional[Card]) -> int:
    if card is None:
        return 0
    if card.card_set in {"CORE", "CORE_HIDDEN"}:
        return 0
    return CRAFT_DUST.get(card.rarity, 0)


def audit_deck(deck: Deck, catalog: Dict[int, Card]) -> DeckAudit:
    class_id = deck.hero_class(catalog)
    hero_class_name = CLASSES.get(class_id, "未知职业")

    main_count = sum(cnt for _, cnt in deck.cards)
    sideboard_count = sum(cnt for _, cnt, _ in deck.sideboards)

    curve_buckets = [0] * 8  # 0..6, 7+
    type_counts: Counter = Counter()
    total_cost_sum = 0
    costed_cards = 0
    main_dust = 0
    sideboard_dust = 0
    legendaries = 0
    epics = 0
    is_highlander = all(cnt == 1 for _, cnt in deck.cards) and main_count >= 25
    is_renathal = False
    tech_found: List[str] = []
    high_cost: List[str] = []
    card_lines: List[str] = []

    sorted_main = sorted(
        deck.cards,
        key=lambda item: (
            catalog[item[0]].cost if item[0] in catalog and catalog[item[0]].cost is not None else 99,
            catalog[item[0]].name if item[0] in catalog else "",
        ),
    )

    for dbf_id, count in sorted_main:
        card = catalog.get(dbf_id)
        if card is None:
            card_lines.append(f"?费 未知卡牌#{dbf_id} x{count}")
            continue
        cost = card.cost if card.cost is not None else 0
        curve_buckets[min(max(cost, 0), 7)] += count
        total_cost_sum += cost * count
        costed_cards += count
        type_counts[TYPE_NAMES.get(card.card_type, "其他")] += count
        main_dust += _card_craft_dust(card) * count
        if card.rarity == "LEGENDARY":
            legendaries += count
        elif card.rarity == "EPIC":
            epics += count
        if card.name == "雷纳索尔王子":
            is_renathal = True
        if card.name in TECH_CARD_LABELS:
            label = TECH_CARD_LABELS[card.name]
            if label not in tech_found:
                tech_found.append(label)
        if cost >= 7 and len(high_cost) < 6:
            high_cost.append(f"{cost}费{card.name}")
        card_lines.append(f"{cost}费 {card.name} x{count}")

    for dbf_id, count, owner_id in deck.sideboards:
        card = catalog.get(dbf_id)
        if card is None:
            continue
        owner = catalog.get(owner_id)
        # Zilliax Deluxe 3000 modules belong to the same 1600-dust card; do not double-charge dust.
        if owner is None or owner.name != "奇利亚斯豪华版3000型":
            sideboard_dust += _card_craft_dust(card) * count
        if card.name in TECH_CARD_LABELS:
            raw_label = TECH_CARD_LABELS[card.name]
            label = f"备牌:{raw_label}"
            if raw_label not in tech_found and label not in tech_found:
                tech_found.append(label)

    curve = tuple(
        (f"{i}费" if i < 7 else "7+费", curve_buckets[i]) for i in range(8)
    )
    avg_cost = (total_cost_sum / costed_cards) if costed_cards else 0.0
    type_summary = " / ".join(f"{k}{v}" for k, v in type_counts.most_common())

    return DeckAudit(
        title=deck.title or f"{hero_class_name}{deck.format}卡组",
        deck_format=deck.format,
        hero_class_name=hero_class_name,
        main_count=main_count,
        sideboard_count=sideboard_count,
        main_dust=main_dust,
        sideboard_dust=sideboard_dust,
        total_dust=main_dust + sideboard_dust,
        avg_cost=avg_cost,
        curve=curve,
        type_summary=type_summary,
        legendary_count=legendaries,
        epic_count=epics,
        is_highlander=is_highlander,
        is_renathal=is_renathal,
        tech_cards=tuple(tech_found),
        high_cost_cards=tuple(high_cost),
        card_lines=tuple(card_lines),
    )


def _fallback_roast(audit: DeckAudit) -> str:
    points: List[str] = []
    if audit.total_dust >= 18000:
        points.append(
            f"整套造价飙到 {audit.total_dust} 尘、塞了 {audit.legendary_count} 张橙卡，这不是打炉石，这是拿奥术之尘砸对面脸。"
        )
    elif audit.total_dust <= 3200:
        points.append(
            f"全套只要 {audit.total_dust} 尘，主打一个「能打死对面绝不多花一分钱」的极简蓝白性价比。"
        )

    if audit.is_highlander and audit.is_renathal:
        points.append("40 宇宙拉满，每局都在赌右手第一张，抓到雷诺是神、抓不到是纯沙包。")
    elif audit.is_highlander:
        points.append("全单张宇宙构筑，牌库稳定性全靠对发牌员的信仰维系。")
    elif audit.is_renathal:
        points.append("带了 40 王子稀释牌库，看来你是真的很爱和对手打满二十分钟膀胱局。")

    if len(audit.tech_cards) >= 4:
        points.append(
            f"塞了一堆针对卡（{'、'.join(audit.tech_cards[:5])}），不知道的还以为你是来帮天梯扫黑除恶的，自己赢点在哪？"
        )
    elif not audit.tech_cards:
        points.append("一张针对卡都不带，主打一个「你打你的、我打我的，谁慢谁先死」。")

    if audit.avg_cost >= 4.2:
        points.append(f"平均费用高达 {audit.avg_cost:.2f}，前四回合大概率只能点技能看对面表演，起手卡手预警拉满。")
    elif audit.avg_cost <= 2.3:
        points.append(f"平均费用低到 {audit.avg_cost:.2f}，对面还没看清你名字，五费已经准备点投降了。")

    if not points:
        points.append("曲线工整、造价适中，看起来像抄的成熟天梯构筑——输了就真的不能怪卡组了。")

    return " ".join(points[:3])


async def generate_deck_roast(
    context: object, umo: str, audit: DeckAudit
) -> Tuple[str, bool]:
    curve_str = " ".join(f"{k}:{v}" for k, v in audit.curve)
    sys_prompt = (
        "你是《炉石传说》资深毒舌牌评老哥，擅长基于真实卡表做精准、幽默、戳肺管子的卡组锐评。\n"
        "严格要求：\n"
        "1. 只能基于下面提供的真实卡表、尘价、曲线和针对卡吐槽，绝对不要编造卡表里不存在的卡牌；\n"
        "2. 输出 90~160 字紧凑纯文本（不要用 Markdown 标题或列表符号），语气犀利好玩但不带脏字人身攻击；\n"
        "3. 末尾给一个一句话构筑评级（如「评级：贪比娱乐卡组 / 豪华钱包战 / 极速毒瘤上分」）。"
    )
    user_prompt = (
        f"卡组名称：{audit.title}\n"
        f"赛制：{audit.deck_format} | 职业：{audit.hero_class_name} | 张数：{audit.main_count}"
        + (f"+{audit.sideboard_count}备牌" if audit.sideboard_count else "")
        + "\n"
        f"奥术之尘：{audit.total_dust}（主牌 {audit.main_dust} + 备牌 {audit.sideboard_dust}）| 橙卡 {audit.legendary_count} 张 / 紫卡 {audit.epic_count} 张\n"
        f"平均费用：{audit.avg_cost:.2f} | 费用曲线：{curve_str} | 构成：{audit.type_summary}\n"
        f"构筑特征：{'宇宙 ' if audit.is_highlander else ''}{'40王子 ' if audit.is_renathal else ''}"
        f"| 针对/标志卡：{'、'.join(audit.tech_cards) or '无'}\n"
        f"完整主牌卡表：\n" + "\n".join(audit.card_lines)
    )
    roast = await call_llm_text(
        context,
        umo,
        system_prompt=sys_prompt,
        user_prompt=user_prompt,
        timeout=18.0,
        scene="卡组锐评",
    )
    if roast and len(roast) >= 15:
        return roast[:320], True
    return _fallback_roast(audit), False


def format_deck_roast_message(audit: DeckAudit, roast_text: str) -> str:
    curve_str = " ".join(f"{k}:{v}" for k, v in audit.curve if v > 0)
    tags = []
    if audit.is_renathal:
        tags.append("40王子")
    if audit.is_highlander:
        tags.append("宇宙")
    tag_str = f" · {'/'.join(tags)}" if tags else ""
    tech_str = "、".join(audit.tech_cards) if audit.tech_cards else "无明显针对卡"
    side_str = f"+{audit.sideboard_count}备牌" if audit.sideboard_count else ""
    return (
        f"【卡组体检 & 毒舌锐评】{audit.title}\n"
        f"概况：{audit.deck_format} · {audit.hero_class_name} · {audit.main_count}{side_str} 张{tag_str}\n"
        f"造价：{audit.total_dust} 尘（橙 {audit.legendary_count} / 紫 {audit.epic_count}） · 均费 {audit.avg_cost:.2f}\n"
        f"曲线：{curve_str}\n"
        f"构成：{audit.type_summary}\n"
        f"针对/核心标记：{tech_str}\n\n"
        f"锐评：{roast_text}"
    )
