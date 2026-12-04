import random
import re
from dataclasses import dataclass, replace
from typing import Dict, List, Optional, Sequence, Tuple

from .guess_card import EXCLUDED_GUESS_SETS
from .hearthstone_data import Card

_TAG_RE = re.compile(r"<[^>]+>")
_DMG_RE = re.compile(r"造成\s*\$?([一二两三四五六七八九十\d]+)\s*点?伤害")
_HEAL_RE = re.compile(r"恢复\s*#?([一二两三四五六七八九十\d]+)\s*点生命值")
_ARMOR_RE = re.compile(r"获得\s*([一二两三四五六七八九十\d]+)\s*点护甲")
_DRAW_RE = re.compile(r"抽\s*([一二两三四五六七八九十\d]+)\s*张牌")
_BUFF_RE = re.compile(r"\+\s*(\d+)\s*/\s*\+\s*(\d+)")

_CN_NUMS = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}


@dataclass(frozen=True)
class YoggCastLog:
    step_no: int
    actor: str
    spell_name: str
    spell_cost: int
    summary: str
    tag: str
    tone: str  # "good" | "bad" | "chaos" | "neutral"
    hp_snapshot: str = ""
    spell_id: str = ""


@dataclass(frozen=True)
class YoggSoloReport:
    player_name: str
    requested_spells: int
    actual_spells: int
    self_hp: int
    self_armor: int
    enemy_hp: int
    enemy_armor: int
    hand_count: int
    damage_to_enemy: int
    damage_to_self: int
    healed_self: int
    ended_early: bool
    end_reason: str
    logs: Tuple[YoggCastLog, ...]
    verdict: str


@dataclass(frozen=True)
class YoggDuelReport:
    p1_name: str
    p2_name: str
    p1_hp: int
    p1_armor: int
    p2_hp: int
    p2_armor: int
    winner: str  # "p1" | "p2" | "draw"
    rounds: int
    total_spells: int
    mvp_line: str
    logs: Tuple[YoggCastLog, ...]
    verdict: str


@dataclass
class _SideState:
    name: str
    hp: int = 30
    armor: int = 0
    board: int = 2
    hand: int = 5
    deck: int = 12
    fatigue: int = 0
    secrets: int = 0
    dmg_dealt: int = 0
    self_dmg: int = 0
    healed: int = 0

    def take_damage(self, amount: int) -> int:
        if amount <= 0:
            return 0
        absorbed = min(self.armor, amount)
        self.armor -= absorbed
        rem = amount - absorbed
        self.hp -= rem
        return amount

    def heal(self, amount: int) -> int:
        if amount <= 0:
            return 0
        before = self.hp
        self.hp = min(30, self.hp + amount)
        return max(0, self.hp - before)

    def draw_cards(self, count: int) -> Tuple[int, int, int]:
        """Return (drawn, burned, fatigue_dmg)."""
        drawn = burned = fat_dmg = 0
        for _ in range(max(0, count)):
            if self.deck <= 0:
                self.fatigue += 1
                self.take_damage(self.fatigue)
                fat_dmg += self.fatigue
                continue
            self.deck -= 1
            if self.hand >= 10:
                burned += 1
            else:
                self.hand += 1
                drawn += 1
        return drawn, burned, fat_dmg

    def hp_text(self) -> str:
        return f"{self.hp}+{self.armor}" if self.armor > 0 else f"{self.hp}"


def collect_yogg_spells(catalog: Dict[int, Card]) -> List[Card]:
    seen = set()
    spells: List[Card] = []
    for card in catalog.values():
        if (
            not card.collectible
            or card.card_type != "SPELL"
            or card.card_set in EXCLUDED_GUESS_SETS
            or card.name in seen
        ):
            continue
        seen.add(card.name)
        spells.append(card)
    return spells


def _clean_text(card: Card) -> str:
    return " ".join(_TAG_RE.sub("", card.text or "").split())


def _parse_num(token: str, default: int = 1, cap: int = 15) -> int:
    if token.isdigit():
        return min(max(int(token), 1), cap)
    return min(max(_CN_NUMS.get(token, default), 1), cap)


def _is_action_spell(card: Card) -> bool:
    """Identify dramatic combat/chaos spells so Yogg movies & PVP duels stay explosive."""
    text = _clean_text(card)
    name = card.name
    if name in {"星界沟通", "大灾变", "末日降临", "扭曲虚空", "绝命乱斗", "变形术", "妖术", "炎爆术", "火球术"}:
        return True
    if _DMG_RE.search(text) or _HEAL_RE.search(text) or _ARMOR_RE.search(text) or _DRAW_RE.search(text):
        return True
    return any(
        kw in text
        for kw in ("消灭", "变形", "随机分配", "弃掉", "奥秘", "武器", "冻结")
    )


def _pick_yogg_spell(
    all_spells: Sequence[Card],
    action_spells: Sequence[Card],
    rng: random.Random,
    action_bias: float = 0.78,
) -> Card:
    if action_spells and rng.random() < action_bias:
        return rng.choice(action_spells)
    return rng.choice(all_spells)


def _cast_one_spell(
    spell: Card,
    caster: _SideState,
    opponent: _SideState,
    yogg_alive: bool,
    rng: random.Random,
    actor_label: str,
    step_no: int,
) -> Tuple[YoggCastLog, bool]:
    """Execute one real Hearthstone spell under Yogg chaos rules. Returns (log, yogg_still_alive)."""
    log, alive = _cast_one_spell_body(
        spell, caster, opponent, yogg_alive, rng, actor_label, step_no
    )
    if not log.spell_id and spell.id:
        log = replace(log, spell_id=spell.id)
    return log, alive


def _cast_one_spell_body(
    spell: Card,
    caster: _SideState,
    opponent: _SideState,
    yogg_alive: bool,
    rng: random.Random,
    actor_label: str,
    step_no: int,
) -> Tuple[YoggCastLog, bool]:
    text = _clean_text(spell)
    name = spell.name
    cost = spell.cost if spell.cost is not None else 0

    def snap() -> str:
        return f"{caster.hp_text()} vs {opponent.hp_text()}"

    # 1. Iconic named chaos moments
    if name == "星界沟通":
        discarded = caster.hand
        caster.hand = 0
        return (
            YoggCastLog(
                step_no,
                actor_label,
                name,
                cost,
                f"法力水晶拉满，但把 {caster.name} 手里 {discarded} 张牌全扔进了虚空！",
                "星界清空",
                "chaos",
                snap(),
            ),
            yogg_alive,
        )

    if (
        name in {"大灾变", "末日降临", "扭曲虚空", "灾祸", "绝命乱斗", "疯狂之灾祸", "火焰之灾祸"}
        or "消灭所有随从" in text
        or "消灭所有其他随从" in text
        or "消灭其他所有随从" in text
    ):
        if name == "绝命乱斗" and yogg_alive and rng.random() < 0.35:
            caster.board = 1
            opponent.board = 0
            return (
                YoggCastLog(
                    step_no,
                    actor_label,
                    name,
                    cost,
                    "酒馆大乱斗烟尘散尽，尤格-萨隆竟然作为唯一胜者活了下来，继续施法！",
                    "乱斗胜出",
                    "chaos",
                    snap(),
                ),
                True,
            )
        caster.board = 0
        opponent.board = 0
        if name == "大灾变":
            caster.hand = 0
        return (
            YoggCastLog(
                step_no,
                actor_label,
                name,
                cost,
                "天地同寿清光全场，尤格-萨隆把自己也送走了，电影提前谢幕！",
                "清场谢幕",
                "chaos",
                snap(),
            ),
            False,
        )

    if (
        "变形" in text
        or name in {"变形术", "妖术", "退化"}
        or ("消灭一个" in text and "随从" in text)
    ):
        # High comedic chance to hit Yogg itself!
        total_targets = max(1, caster.board + opponent.board)
        hit_yogg = yogg_alive and (rng.random() < max(0.32, 1.0 / total_targets))
        if hit_yogg:
            caster.board = max(0, caster.board - 1)
            action = "变成了一只无辜的 1/1 小羊/青蛙" if ("变形" in text or name in {"变形术", "妖术"}) else "当场精准处决"
            return (
                YoggCastLog(
                    step_no,
                    actor_label,
                    name,
                    cost,
                    f"精准指向自己——尤格-萨隆被{action}，电影戛然而止！",
                    "自爆谢幕",
                    "chaos",
                    snap(),
                ),
                False,
            )
        if opponent.board > 0 and rng.random() < 0.65:
            opponent.board -= 1
            return (
                YoggCastLog(
                    step_no, actor_label, name, cost, f"解决掉 {opponent.name} 的一个随从。", "单解", "good", snap()
                ),
                yogg_alive,
            )
        caster.board = max(1, caster.board - 1)
        return (
            YoggCastLog(
                step_no, actor_label, name, cost, f"误伤 {caster.name} 的一个友方随从。", "友军误伤", "bad", snap()
            ),
            yogg_alive,
        )

    # 2. Damage spells
    dmg_match = _DMG_RE.search(text)
    if dmg_match:
        dmg = _parse_num(dmg_match.group(1), default=3, cap=15)
        if "随机分配" in text:
            to_face = rng.randint(max(1, dmg // 3), dmg)
            if "所有其他角色" in text or "所有角色" in text:
                e_hit = to_face // 2
                s_hit = max(1, to_face - e_hit)
                opponent.take_damage(e_hit)
                caster.take_damage(s_hit)
                caster.dmg_dealt += e_hit
                caster.self_dmg += s_hit
                return (
                    YoggCastLog(
                        step_no,
                        actor_label,
                        name,
                        cost,
                        f"漫天弹幕乱飞！砸了 {opponent.name} {e_hit} 血，顺便反伤自己 {s_hit} 血！",
                        "弹幕狂欢",
                        "chaos",
                        snap(),
                    ),
                    yogg_alive,
                )
            opponent.take_damage(to_face)
            caster.dmg_dealt += to_face
            return (
                YoggCastLog(
                    step_no,
                    actor_label,
                    name,
                    cost,
                    f"弹幕扫射敌阵，累计命中 {opponent.name} 脸部 {to_face} 点伤害！",
                    "弹幕糊脸",
                    "good",
                    snap(),
                ),
                yogg_alive,
            )
        if "所有敌人" in text:
            opponent.take_damage(dmg)
            caster.dmg_dealt += dmg
            cleared = min(opponent.board, 1 if dmg < 4 else opponent.board)
            opponent.board -= cleared
            return (
                YoggCastLog(
                    step_no,
                    actor_label,
                    name,
                    cost,
                    f"横扫敌阵！对 {opponent.name} 造成 {dmg} 点伤害" + (f"并清掉 {cleared} 个随从。" if cleared else "。"),
                    "敌方 AOE",
                    "good",
                    snap(),
                ),
                yogg_alive,
            )
        if "所有角色" in text:
            opponent.take_damage(dmg)
            caster.take_damage(dmg)
            caster.dmg_dealt += dmg
            caster.self_dmg += dmg
            if dmg >= 5:
                caster.board = max(0, caster.board - 1)
                opponent.board = max(0, opponent.board - 1)
            return (
                YoggCastLog(
                    step_no,
                    actor_label,
                    name,
                    cost,
                    f"无差别轰炸！双方英雄各吃 {dmg} 点伤害！",
                    "全场轰炸",
                    "chaos",
                    snap(),
                ),
                yogg_alive and not (dmg >= 5 and caster.board == 0),
            )
        if "所有随从" in text:
            if dmg >= 5 and yogg_alive and rng.random() < 0.45:
                caster.board = 0
                opponent.board = 0
                return (
                    YoggCastLog(
                        step_no,
                        actor_label,
                        name,
                        cost,
                        f"全场随从挨了 {dmg} 伤，尤格-萨隆血量见底提前退场！",
                        "清场退场",
                        "chaos",
                        snap(),
                    ),
                    False,
                )
            opponent.board = max(0, opponent.board - 1)
            return (
                YoggCastLog(
                    step_no, actor_label, name, cost, f"全场随从受到 {dmg} 点伤害，场面一阵兵荒马乱。", "AOE", "neutral", snap()
                ),
                yogg_alive,
            )

        # Single-target or random-target damage
        roll = rng.random()
        if roll < 0.44:
            opponent.take_damage(dmg)
            caster.dmg_dealt += dmg
            tag = "暴击糊脸" if dmg >= 6 else "直伤打脸"
            return (
                YoggCastLog(
                    step_no, actor_label, name, cost, f"精准砸在 {opponent.name} 脸上，造成 {dmg} 点伤害！", tag, "good", snap()
                ),
                yogg_alive,
            )
        if roll < 0.78:
            caster.take_damage(dmg)
            caster.self_dmg += dmg
            tag = "大脸接炮" if dmg >= 6 else "反手砸己"
            return (
                YoggCastLog(
                    step_no, actor_label, name, cost, f"拐弯砸向自己！{caster.name} 惨吃 {dmg} 点伤害！", tag, "bad", snap()
                ),
                yogg_alive,
            )
        if opponent.board > 0:
            opponent.board -= 1
            return (
                YoggCastLog(
                    step_no, actor_label, name, cost, f"顺手点掉了 {opponent.name} 的一个随从（{dmg} 伤）。", "解场", "good", snap()
                ),
                yogg_alive,
            )
        if yogg_alive and dmg >= 5 and rng.random() < 0.5:
            return (
                YoggCastLog(
                    step_no, actor_label, name, cost, f"一发 {dmg} 伤直接把尤格-萨隆轰碎，电影提前谢幕！", "自爆谢幕", "chaos", snap()
                ),
                False,
            )
        return (
            YoggCastLog(
                step_no, actor_label, name, cost, f"砸在了自己随从身上（{dmg} 伤），毫无波澜。", "擦伤", "neutral", snap()
            ),
            yogg_alive,
        )

    # 3. Healing spells
    heal_match = _HEAL_RE.search(text)
    if heal_match:
        heal = _parse_num(heal_match.group(1), default=4, cap=15)
        if rng.random() < 0.55:
            actual = caster.heal(heal)
            caster.healed += actual
            return (
                YoggCastLog(
                    step_no, actor_label, name, cost, f"圣光照耀 {caster.name}，恢复 {actual} 点生命值。", "奶自己", "good", snap()
                ),
                yogg_alive,
            )
        actual = opponent.heal(heal)
        return (
            YoggCastLog(
                step_no, actor_label, name, cost, f"叛变奶了 {opponent.name} {actual} 口血，血压拉满！", "资敌回血", "bad", snap()
            ),
            yogg_alive,
        )

    # 4. Armor spells
    armor_match = _ARMOR_RE.search(text)
    if armor_match:
        armor = _parse_num(armor_match.group(1), default=4, cap=12)
        caster.armor += armor
        return (
            YoggCastLog(
                step_no, actor_label, name, cost, f"{caster.name} 获得 {armor} 点护甲，安全感提升。", "叠甲", "good", snap()
            ),
            yogg_alive,
        )

    # 5. Draw spells
    draw_match = _DRAW_RE.search(text)
    if draw_match:
        cnt = _parse_num(draw_match.group(1), default=1, cap=6)
        drawn, burned, fat_dmg = caster.draw_cards(cnt)
        caster.self_dmg += fat_dmg
        if fat_dmg > 0:
            return (
                YoggCastLog(
                    step_no, actor_label, name, cost, f"牌库抽干！{caster.name} 惨吃 {fat_dmg} 点疲劳伤害！", "疲劳抽死", "bad", snap()
                ),
                yogg_alive,
            )
        if burned > 0:
            return (
                YoggCastLog(
                    step_no, actor_label, name, cost, f"抽 {drawn} 张、爆掉 {burned} 张关键牌，心在滴血！", "爆牌", "bad", snap()
                ),
                yogg_alive,
            )
        return (
            YoggCastLog(
                step_no, actor_label, name, cost, f"{caster.name} 稳稳补充 {drawn} 张手牌。", "过牌", "good", snap()
            ),
            yogg_alive,
        )

    # 6. Discard / Secret / Summon / Specific Hearthstone mechanics
    if "弃掉" in text:
        lost = min(caster.hand, 2)
        caster.hand -= lost
        return (
            YoggCastLog(
                step_no, actor_label, name, cost, f"随手把 {caster.name} 的 {lost} 张手牌扔进了垃圾桶。", "弃牌", "bad", snap()
            ),
            yogg_alive,
        )
    if "SECRET" in spell.mechanics or "奥秘" in text:
        caster.secrets = min(5, caster.secrets + 1)
        return (
            YoggCastLog(
                step_no, actor_label, name, cost, f"{caster.name} 头顶亮起一盏圣诞树奥秘（当前 {caster.secrets} 个）。", "挂奥秘", "good", snap()
            ),
            yogg_alive,
        )
    if "召唤" in text:
        caster.board = min(7, caster.board + 1)
        return (
            YoggCastLog(
                step_no, actor_label, name, cost, f"为 {caster.name} 召唤来援军撑场（场上 {caster.board} 怪）。", "铺场", "good", snap()
            ),
            yogg_alive,
        )
    if "冻结" in text:
        return (
            YoggCastLog(
                step_no, actor_label, name, cost, f"寒气四溢！顺手把 {opponent.name} 的随从冻成了冰雕。", "冰冻控场", "good", snap()
            ),
            yogg_alive,
        )
    if "沉默" in text:
        return (
            YoggCastLog(
                step_no, actor_label, name, cost, "随手丢出一记沉默，把场上的花里胡哨效果全抹平了。", "沉默净化", "neutral", snap()
            ),
            yogg_alive,
        )
    if "武器" in text:
        swing = rng.randint(2, 4)
        opponent.take_damage(swing)
        caster.dmg_dealt += swing
        return (
            YoggCastLog(
                step_no, actor_label, name, cost, f"给 {caster.name} 塞了把武器顺手糊了 {opponent.name} {swing} 血！", "提刀砍脸", "good", snap()
            ),
            yogg_alive,
        )
    if "发现" in text or "置入" in text or "复制" in text:
        if caster.hand < 10:
            caster.hand += 1
            return (
                YoggCastLog(
                    step_no, actor_label, name, cost, f"随机变出一张神秘资源塞进 {caster.name} 手里（手牌 {caster.hand}）。", "补资源", "good", snap()
                ),
                yogg_alive,
            )
        return (
            YoggCastLog(
                step_no, actor_label, name, cost, f"{caster.name} 手牌已满 10 张，衍生牌当场化作青烟！", "爆衍生", "bad", snap()
            ),
            yogg_alive,
        )
    if "法力值消耗" in text:
        return (
            YoggCastLog(
                step_no, actor_label, name, cost, "古神给手牌疯狂洗牌改费，谁也不知道下回合能打出什么。", "魔改费用", "chaos", snap()
            ),
            yogg_alive,
        )
    buff_m = _BUFF_RE.search(text)
    if buff_m:
        ba, bh = buff_m.group(1), buff_m.group(2)
        if rng.random() < 0.55:
            return (
                YoggCastLog(
                    step_no, actor_label, name, cost, f"给自家随从套上 +{ba}/+{bh} 强力强化！", "贴Buff", "good", snap()
                ),
                yogg_alive,
            )
        return (
            YoggCastLog(
                step_no, actor_label, name, cost, f"内鬼操作！反手给 {opponent.name} 的随从贴了 +{ba}/+{bh}！", "资敌Buff", "bad", snap()
            ),
            yogg_alive,
        )

    # Exotic utility spell
    return (
        YoggCastLog(
            step_no, actor_label, name, cost, "触发了一段古神才能看懂的神秘特效，全场陷入短暂沉默。", "古神整活", "neutral", snap()
        ),
        yogg_alive,
    )


def _mvp_priority(log: YoggCastLog, someone_died: bool) -> int:
    if someone_died:
        return 100
    if log.tag in {"清场谢幕", "自爆谢幕", "星界清空", "乱斗胜出"}:
        return 75
    if log.tag in {"暴击糊脸", "大脸接炮", "全场轰炸", "弹幕狂欢", "疲劳抽死"}:
        return 60
    if log.tag in {"敌方 AOE", "弹幕糊脸", "直伤打脸", "反手砸己", "提刀砍脸", "资敌回血", "爆牌"}:
        return 40
    if log.tone == "chaos":
        return 35
    return 10


def simulate_yogg_solo(
    spells: Sequence[Card],
    requested_spells: int = 10,
    player_name: str = "你",
    rng: Optional[random.Random] = None,
) -> YoggSoloReport:
    r = rng or random.Random()
    count = max(1, min(int(requested_spells), 20))
    action_spells = [s for s in spells if _is_action_spell(s)]
    caster = _SideState(player_name, hp=30, board=2, hand=6, deck=12)
    enemy = _SideState("对手", hp=30, board=3, hand=5, deck=12)

    logs: List[YoggCastLog] = []
    yogg_alive = True
    ended_early = False
    end_reason = "全部法术施放完毕，平安散场。"

    for idx in range(1, count + 1):
        spell = _pick_yogg_spell(spells, action_spells, r, action_bias=0.76)
        log, yogg_alive = _cast_one_spell(
            spell, caster, enemy, yogg_alive, r, f"#{idx}", idx
        )
        logs.append(log)
        if caster.hp <= 0:
            ended_early = True
            end_reason = f"第 {idx} 个法术《{spell.name}》把施法者送走，电影提前谢幕！"
            break
        if enemy.hp <= 0:
            ended_early = True
            end_reason = f"第 {idx} 个法术《{spell.name}》将对手当场轰杀，完美散场！"
            break
        if not yogg_alive:
            ended_early = True
            end_reason = f"第 {idx} 个法术《{spell.name}》让尤格-萨隆提前退场，电影谢幕！"
            break

    if caster.hp <= 0:
        verdict = "古神亲手把导演送进了太平间，这就是赞美尤格萨隆的代价！"
    elif enemy.hp <= 0:
        verdict = "影帝级尤格萨隆！单卡清账带走对面，建议立刻赞美古神！"
    elif not yogg_alive and len(logs) <= 3:
        verdict = f"花 10 费拍下古神，只演了 {len(logs)} 幕就原地退场，退票！"
    elif caster.dmg_dealt >= caster.self_dmg + 8:
        verdict = "今天傻龙站在你这边，血赚不亏，这波电影票值回票价！"
    elif caster.self_dmg >= caster.dmg_dealt + 6:
        verdict = "古神收了对面黑钱？全场专注殴打自己人，血压已拉满。"
    else:
        verdict = "一番酣畅淋漓的随机整活，双方都看傻了眼——敬古神！"

    return YoggSoloReport(
        player_name=player_name,
        requested_spells=count,
        actual_spells=len(logs),
        self_hp=caster.hp,
        self_armor=caster.armor,
        enemy_hp=enemy.hp,
        enemy_armor=enemy.armor,
        hand_count=caster.hand,
        damage_to_enemy=caster.dmg_dealt,
        damage_to_self=caster.self_dmg,
        healed_self=caster.healed,
        ended_early=ended_early,
        end_reason=end_reason,
        logs=tuple(logs),
        verdict=verdict,
    )


def simulate_yogg_duel(
    spells: Sequence[Card],
    p1_name: str,
    p2_name: str,
    rng: Optional[random.Random] = None,
) -> YoggDuelReport:
    r = rng or random.Random()
    action_spells = [s for s in spells if _is_action_spell(s)]
    p1 = _SideState(p1_name, hp=30, board=2, hand=5, deck=14)
    p2 = _SideState(p2_name, hp=30, board=2, hand=5, deck=14)

    logs: List[YoggCastLog] = []
    step_no = 0
    rounds = 0
    mvp_line = "古神全场划水，平分秋色。"
    max_chaos_score = -1

    for rnd in range(1, 9):
        rounds = rnd
        for actor_side, target_side, code in ((p1, p2, "P1"), (p2, p1, "P2")):
            actor_side.board = max(1, min(7, actor_side.board + 1))
            yogg_alive = True
            burst = r.randint(2, 3)
            for _ in range(burst):
                step_no += 1
                spell = _pick_yogg_spell(spells, action_spells, r, action_bias=0.84)
                log, yogg_alive = _cast_one_spell(
                    spell, actor_side, target_side, yogg_alive, r, code, step_no
                )
                logs.append(log)

                someone_died = p1.hp <= 0 or p2.hp <= 0
                chaos_score = _mvp_priority(log, someone_died)
                if chaos_score >= max_chaos_score:
                    max_chaos_score = chaos_score
                    mvp_line = f"第 {step_no} 幕 · {actor_side.name} 的《{spell.name}》：{log.summary}"

                if someone_died or not yogg_alive:
                    break
            if p1.hp <= 0 or p2.hp <= 0:
                break
        if p1.hp <= 0 or p2.hp <= 0 or len(logs) >= 22:
            break

    if p1.hp <= 0 and p2.hp <= 0:
        winner = "draw"
        verdict = "双双在古神烟花中同归于尽！这局唯一的赢家是尤格-萨隆。"
    elif p2.hp <= 0 or (p1.hp > 0 and p1.hp + p1.armor > p2.hp + p2.armor):
        winner = "p1"
        verdict = (
            f"{p1.name} 获胜！古神垂青，直接把 {p2.name} 轰成了背景板！"
            if p2.hp <= 0
            else f"激战 {rounds} 轮后 {p1.name} 凭借更高血线险胜 {p2.name}！"
        )
    elif p1.hp <= 0 or (p2.hp + p2.armor > p1.hp + p1.armor):
        winner = "p2"
        verdict = (
            f"{p2.name} 反杀获胜！{p1.name} 挑起的傻龙决斗把自己送走了！"
            if p1.hp <= 0
            else f"激战 {rounds} 轮后 {p2.name} 稳住血量笑到了最后！"
        )
    else:
        winner = "draw"
        verdict = f"双方鏖战 {rounds} 轮血量完全一致，古神宣布握手言和！"

    return YoggDuelReport(
        p1_name=p1.name,
        p2_name=p2.name,
        p1_hp=p1.hp,
        p1_armor=p1.armor,
        p2_hp=p2.hp,
        p2_armor=p2.armor,
        winner=winner,
        rounds=rounds,
        total_spells=len(logs),
        mvp_line=mvp_line,
        logs=tuple(logs[:22]),
        verdict=verdict,
    )
