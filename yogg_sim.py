import random
import re
from dataclasses import dataclass, replace
from typing import Dict, List, Optional, Sequence, Tuple

from .guess_card import EXCLUDED_GUESS_SETS
from .hearthstone_data import Card

_TAG_RE = re.compile(r"<[^>]+>")
_CJK_SPACE_RE = re.compile(
    r"(?<=[\u4e00-\u9fff，。：；！？（）、\d$#])\s+(?=[\u4e00-\u9fff，。：；！？（）、\d$#])"
)
_DMG_RE = re.compile(r"造成\s*\$?([一二两三四五六七八九十\d]+)\s*点?伤害")
_HEAL_RE = re.compile(r"恢复\s*#?([一二两三四五六七八九十\d]+)\s*点生命值")
_ARMOR_RE = re.compile(r"获得\s*([一二两三四五六七八九十\d]+)\s*点护甲")
_DRAW_RE = re.compile(r"抽\s*([一二两三四五六七八九十\d]+)\s*张(?:[^\u3002，；]{0,4})?牌")
_BUFF_RE = re.compile(r"\+\s*(\d+)\s*/\s*\+\s*(\d+)")
_TRANSFORM_INTO_RE = re.compile(
    r"变形成?为(?:一个|一只|一头|一名|一张)?([^。；！]+?)(?:$|，然后|，并|，该|。)"
)
_COND_SUFFIX_RE = re.compile(
    r"(?:荣誉消灭|超杀|压轴|连击|腐蚀|再次腐蚀|延系|流放|过载|法术迸发|注能（\d+）|奖励)[:：][^。]*。?"
)
_UPGRADE_PAREN_RE = re.compile(r"（[^）]*(?:升级|保留其原始法力值消耗|重复此效果)[^）]*）")
_TRIBE_TARGET_RE = re.compile(r"(?:一个|一名|一只)(?:亡灵|恶魔|野兽|机械|龙|海盗|鱼人|图腾|元素|纳迦)")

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

# Explicit targeting scopes separating targeted spells from untargeted AOE / fixed / random spells.
TARGETED_SCOPES = frozenset(
    {
        "ENEMY_MINION",
        "FRIENDLY_MINION",
        "ANY_MINION",
        "TRIBE_MINION",
        "ENEMY_CHAR",
        "FRIENDLY_CHAR",
        "ANY_CHAR",
    }
)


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


@dataclass
class _YoggState:
    alive: bool = True
    hp: int = 5
    max_hp: int = 5

    def take_damage(self, amount: int) -> bool:
        """Apply damage to Yogg-Saron. Returns True if Yogg dies."""
        if not self.alive or amount <= 0:
            return False
        self.hp -= amount
        if self.hp <= 0:
            self.hp = 0
            self.alive = False
            return True
        return False

    def heal(self, amount: int) -> int:
        if not self.alive or amount <= 0:
            return 0
        before = self.hp
        self.hp = min(self.max_hp, self.hp + amount)
        return max(0, self.hp - before)

    def buff(self, health_gain: int):
        if not self.alive or health_gain <= 0:
            return
        self.max_hp += health_gain
        self.hp += health_gain


def _clean_text(card: Card) -> str:
    raw = _TAG_RE.sub("", card.text or "")
    collapsed = " ".join(raw.split())
    return _CJK_SPACE_RE.sub("", collapsed).strip()


def _is_quest_spell(card: Card) -> bool:
    if "QUEST" in card.mechanics or "SIDEQUEST" in card.mechanics:
        return True
    text = _clean_text(card)
    return text.startswith(("任务：", "任务线：", "支线任务："))


def collect_yogg_spells(catalog: Dict[int, Card]) -> List[Card]:
    seen = set()
    spells: List[Card] = []
    for card in catalog.values():
        if (
            not card.collectible
            or card.card_type != "SPELL"
            or card.card_set in EXCLUDED_GUESS_SETS
            or card.name in seen
            or _is_quest_spell(card)
        ):
            continue
        seen.add(card.name)
        spells.append(card)
    return spells


def _parse_num(token: str, default: int = 1, cap: int = 15) -> int:
    if token.isdigit():
        return min(max(int(token), 1), cap)
    return min(max(_CN_NUMS.get(token, default), 1), cap)


def _strip_secondary_clauses(text: str) -> str:
    cleaned = _UPGRADE_PAREN_RE.sub("", text)
    cleaned = _COND_SUFFIX_RE.sub("", cleaned)
    return cleaned.strip()


def _resolve_choose_one(text: str, rng: random.Random) -> str:
    """In Hearthstone, Yogg casts a random branch of Choose One (抉择) spells."""
    if not text.startswith("抉择：") and "抉择：" not in text:
        return text
    _, _, rest = text.partition("抉择：")
    parts = re.split(r"[；;，,]或者", rest)
    options = [p.strip(" 。；;") for p in parts if p.strip(" 。；;")]
    if len(options) >= 2:
        return rng.choice(options)
    return rest.strip()


def infer_spell_target_scope(clause: str, *, default: str = "ANY_CHAR") -> str:
    """Infer Hearthstone legal target scope from a cleaned Chinese spell clause."""
    t = clause.strip()
    if not t:
        return default

    # 1. Untargeted AOE / multi-entity scopes
    if "所有敌方角色" in t or "所有敌人" in t:
        return "AOE_ALL_ENEMIES"
    if "所有敌方随从" in t or "敌方所有随从" in t:
        return "AOE_ENEMY_MINIONS"
    if "所有友方角色" in t or "你的所有角色" in t:
        return "AOE_ALL_FRIENDLIES"
    if "所有友方随从" in t or "你的所有随从" in t or "将你的随从" in t:
        return "AOE_FRIENDLY_MINIONS"
    if "所有其他角色" in t or "所有角色" in t:
        return "AOE_ALL_CHARS"
    if "所有其他随从" in t or "其他所有随从" in t or "所有随从" in t:
        return "AOE_ALL_MINIONS"
    if "双方英雄" in t or "每个英雄" in t:
        return "BOTH_HEROES"

    # 2. Untargeted random-distribution / random-selection scopes
    if "随机分配" in t or "分配到" in t or "发射" in t:
        if "敌方随从" in t:
            return "RANDOM_ENEMY_MINIONS"
        if "友方角色" in t:
            return "RANDOM_FRIENDLY_CHARS"
        if "友方随从" in t:
            return "RANDOM_FRIENDLY_MINIONS"
        if "敌人" in t or "敌方角色" in t:
            return "RANDOM_ENEMIES"
        if "所有随从" in t:
            return "RANDOM_ALL_MINIONS"
        return "RANDOM_ALL_CHARS"

    if "随机" in t:
        if re.search(r"随机[^。；]*敌方随从|随机敌方随从", t):
            return "RANDOM_ENEMY_MINIONS"
        if re.search(r"随机[^。；]*友方随从|随机友方随从", t):
            return "RANDOM_FRIENDLY_MINIONS"
        if re.search(r"随机[^。；]*(?:一个敌人|敌方角色|敌人)", t):
            return "RANDOM_ENEMIES"
        if re.search(r"随机[^。；]*友方角色", t):
            return "RANDOM_FRIENDLY_CHARS"

    # 3. Untargeted fixed hero scopes
    if re.search(r"(?:对|为|向)敌方英雄", t) and "随从" not in t:
        return "ENEMY_HERO"
    if re.search(r"(?:对|为|向)你的英雄", t) and not re.search(r"一个(?:敌方|友方)?随从|一个(?:敌方|友方)?角色|一个敌人", t):
        return "SELF_HERO"

    # 4. Explicit targeted scopes (strictly constrained to legal entities!)
    if "一个敌方随从" in t or "一名敌方随从" in t or "敌方随从" in t:
        return "ENEMY_MINION"
    if "一个友方随从" in t or "一名友方随从" in t or "友方随从" in t:
        return "FRIENDLY_MINION"
    if _TRIBE_TARGET_RE.search(t):
        return "TRIBE_MINION"
    if (
        "一个随从" in t
        or "一名随从" in t
        or "受伤的随从" in t
        or "未受伤的随从" in t
        or "目标随从" in t
        or "一个攻击力" in t
        or "一个生命值" in t
        or "一个法力值" in t
    ):
        return "ANY_MINION"
    if "一个敌方角色" in t or "一名敌方角色" in t or "一个敌人" in t or "一名敌人" in t:
        return "ENEMY_CHAR"
    if "一个友方角色" in t or "一名友方角色" in t:
        return "FRIENDLY_CHAR"
    if "一个角色" in t or "一名角色" in t:
        return "ANY_CHAR"

    return default


def extract_transform_outcome(spell_name: str, text: str) -> Tuple[str, bool]:
    """Return (transform_target_description, affects_board_minions) from real card text."""
    # Filter out non-board transforms (hero power / hand / deck / self-transform cards).
    if "英雄技能替换为" in text:
        return "替换英雄技能", False
    if (
        "手牌中" in text
        or "牌库中" in text
        or "变形成为该法术的复制" in text
        or "变成一张随机" in text
    ):
        return "变形手牌/牌库中的卡牌", False

    m = _TRANSFORM_INTO_RE.search(text)
    if m:
        raw = m.group(1).strip(" 。，；：")
        raw = re.sub(r"^(?:你发现的|你另选的|一只|一个|一头|一名)", "", raw).strip()
        if raw == "鱼人":
            raw = "随机鱼人"
        elif raw == "传说随从":
            raw = "随机传说随从"
        elif raw == "不同的随从":
            raw = "另一个不同的随从"
        if raw:
            return raw, True

    if spell_name == "变形术":
        return "1/1的绵羊", True
    if spell_name == "妖术":
        return "0/1并具有嘲讽的青蛙", True
    if spell_name in {"退化", "衰变"}:
        return "法力值消耗减少（1）点的随从", True
    if spell_name == "异变":
        return "法力值消耗增加（1）点的随从", True
    return "另一个随机随从", True


def _pick_entity(
    scope: str,
    caster: _SideState,
    opponent: _SideState,
    yogg: _YoggState,
    rng: random.Random,
) -> Optional[str]:
    """Sample one legal entity token according to Hearthstone target rules.

    Tokens: 'self_hero', 'enemy_hero', 'yogg', 'friendly_minion', 'enemy_minion', or None (fizzle).
    """
    if scope == "SELF_HERO":
        return "self_hero"
    if scope == "ENEMY_HERO":
        return "enemy_hero"

    other_friendly = max(0, caster.board - (1 if yogg.alive else 0))
    friendly_minions = (["yogg"] if yogg.alive else []) + ["friendly_minion"] * other_friendly
    enemy_minions = ["enemy_minion"] * max(0, opponent.board)

    if scope in {"ENEMY_MINION", "RANDOM_ENEMY_MINIONS"}:
        pool = enemy_minions
    elif scope in {"FRIENDLY_MINION", "RANDOM_FRIENDLY_MINIONS"}:
        pool = friendly_minions
    elif scope == "ANY_MINION":
        pool = friendly_minions + enemy_minions
    elif scope == "TRIBE_MINION":
        # Yogg-Saron has no minion tribe (neither Undead nor Beast/Demon/etc.).
        pool = ["friendly_minion"] * other_friendly + enemy_minions
        if not pool or rng.random() < 0.45:
            return None
    elif scope in {"ENEMY_CHAR", "RANDOM_ENEMIES"}:
        pool = ["enemy_hero"] + enemy_minions
    elif scope in {"FRIENDLY_CHAR", "RANDOM_FRIENDLY_CHARS"}:
        pool = ["self_hero"] + friendly_minions
    else:  # ANY_CHAR
        pool = ["self_hero", "enemy_hero"] + friendly_minions + enemy_minions

    return rng.choice(pool) if pool else None


def _kill_yogg(caster: _SideState, yogg: _YoggState):
    if yogg.alive:
        yogg.alive = False
        yogg.hp = 0
        caster.board = max(0, caster.board - 1)


def _is_action_spell(card: Card) -> bool:
    """Identify dramatic combat/chaos spells so Yogg movies & PVP duels stay explosive."""
    text = _clean_text(card)
    name = card.name
    if name in {
        "星界沟通",
        "大灾变",
        "末日降临",
        "扭曲虚空",
        "绝命乱斗",
        "变形术",
        "变形术：野猪",
        "变形术：水母",
        "跳吧，虫子！",
        "妖术",
        "炎爆术",
        "火球术",
    }:
        return True
    if _DMG_RE.search(text) or _HEAL_RE.search(text) or _ARMOR_RE.search(text) or _DRAW_RE.search(text):
        return True
    return any(
        kw in text
        for kw in ("消灭", "变形", "随机分配", "弃掉", "奥秘", "武器", "冻结", "移回", "控制权")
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
    yogg: _YoggState,
    rng: random.Random,
    actor_label: str,
    step_no: int,
) -> YoggCastLog:
    """Execute one real Hearthstone spell under authentic targeting rules."""
    log = _cast_one_spell_body(spell, caster, opponent, yogg, rng, actor_label, step_no)
    if not log.spell_id and spell.id:
        log = replace(log, spell_id=spell.id)
    return log


def _find_clause(clauses: Sequence[str], predicate) -> str:
    for cl in clauses:
        if predicate(cl):
            return cl
    return clauses[0] if clauses else ""


def _split_clauses(text: str) -> List[str]:
    return [c.strip() for c in re.split(r"[。；;]", text) if c.strip()]


def _cast_one_spell_body(
    spell: Card,
    caster: _SideState,
    opponent: _SideState,
    yogg: _YoggState,
    rng: random.Random,
    actor_label: str,
    step_no: int,
) -> YoggCastLog:
    raw_text = _clean_text(spell)
    name = spell.name
    cost = spell.cost if spell.cost is not None else 0

    def snap() -> str:
        return f"{caster.hp_text()} vs {opponent.hp_text()}"

    def make_log(summary: str, tag: str, tone: str) -> YoggCastLog:
        return YoggCastLog(step_no, actor_label, name, cost, summary, tag, tone, snap(), spell.id)

    # ------------------------------------------------------------------
    # 0. Priority non-combat / trigger spells (Secrets, Quests, Hero Power)
    # ------------------------------------------------------------------
    if "SECRET" in spell.mechanics or "奥秘：" in raw_text:
        caster.secrets = min(5, caster.secrets + 1)
        return make_log(
            f"（非指向）{caster.name} 头顶亮起一盏圣诞树奥秘（当前 {caster.secrets} 个）。",
            "挂奥秘",
            "good",
        )

    if _is_quest_spell(spell):
        return make_log(
            f"（非指向）为 {caster.name} 挂起了一项漫长任务，现场暂时无事发生。",
            "挂任务",
            "neutral",
        )

    if "英雄技能替换为" in raw_text:
        return make_log(
            f"（非指向）将 {caster.name} 的英雄技能替换为强力新技能！",
            "强化技能",
            "good",
        )

    if name == "星界沟通":
        discarded = caster.hand
        caster.hand = 0
        return make_log(
            f"（非指向）法力水晶拉满，但把 {caster.name} 手里 {discarded} 张牌全扔进了虚空！",
            "星界清空",
            "chaos",
        )

    # Resolve Choose One (抉择) & strip trailing conditional keyword blocks (荣誉消灭/压轴/腐蚀等)
    chosen_text = _resolve_choose_one(raw_text, rng)
    text = _strip_secondary_clauses(chosen_text) or chosen_text
    clauses = _split_clauses(text)

    # ------------------------------------------------------------------
    # 1. Board-wide sweepers & iconic chaos clears
    # ------------------------------------------------------------------
    if (
        name in {"大灾变", "末日降临", "扭曲虚空", "灾祸", "绝命乱斗", "疯狂之灾祸", "火焰之灾祸", "剧毒之种"}
        or "消灭所有随从" in text
        or "消灭所有其他随从" in text
        or "消灭其他所有随从" in text
    ):
        if name == "绝命乱斗" and yogg.alive and rng.random() < 0.35:
            caster.board = 1
            opponent.board = 0
            return make_log(
                "（非指向）酒馆大乱斗烟尘散尽，尤格-萨隆竟作为唯一胜者活了下来，继续施法！",
                "乱斗胜出",
                "chaos",
            )
        prev_c, prev_o = caster.board, opponent.board
        _kill_yogg(caster, yogg)
        caster.board = 0
        opponent.board = 0
        if name == "大灾变":
            lost = min(caster.hand, 2) if "弃两张牌" in text else caster.hand
            caster.hand -= lost
            return make_log(
                f"（非指向）大灾变清光全场并弃掉 {lost} 张手牌，尤格-萨隆也灰飞烟灭，电影谢幕！",
                "清场谢幕",
                "chaos",
            )
        if name == "剧毒之种":
            caster.board = min(7, prev_c)
            opponent.board = min(7, prev_o)
            return make_log(
                "（非指向）全场随从化作 2/2 树人，尤格-萨隆也变成树苗退场，电影提前谢幕！",
                "清场谢幕",
                "chaos",
            )
        return make_log(
            "（非指向）天地同寿清光全场随从，尤格-萨隆把自己也送走了，电影提前谢幕！",
            "清场谢幕",
            "chaos",
        )

    # ------------------------------------------------------------------
    # 2. Polymorph / Transform spells (dynamic target form + strict scope!)
    # ------------------------------------------------------------------
    if "变形" in text or name in {"变形术", "妖术", "退化", "衰变", "异变"}:
        outcome, affects_board = extract_transform_outcome(name, text)
        if not affects_board:
            return make_log(
                "（非指向）触发手牌或牌库变形效果，场上随从安然无恙。",
                "牌库变形",
                "chaos",
            )

        # Dual-sided special spell: 始源之潮 (enemy -1 cost, friendly +1 cost)
        if name == "始源之潮" or ("将敌方随从变形" in text and "将友方随从变形" in text):
            _kill_yogg(caster, yogg)
            caster.board = max(1, caster.board + 1)
            return make_log(
                "（非指向）敌方随从降 1 费、友方随从升 1 费，尤格-萨隆也被进化离场，电影谢幕！",
                "变形谢幕",
                "chaos",
            )

        tf_clause = _find_clause(clauses, lambda c: "变形" in c)
        scope = infer_spell_target_scope(tf_clause, default="ANY_MINION")

        # 2a. Untargeted AOE / random enemy-only transform (e.g. 衰变 / 衰变飞弹)
        if scope in {"AOE_ENEMY_MINIONS", "RANDOM_ENEMY_MINIONS"}:
            if opponent.board <= 0:
                return make_log(
                    "（非指向·仅敌方）对手场上空无一怪，变形效果落空。",
                    "目标落空",
                    "neutral",
                )
            return make_log(
                f"（非指向·仅敌方）将 {opponent.name} 的随从变形成为「{outcome}」，尤格安然无恙！",
                "敌方变形",
                "good",
            )

        # 2b. Untargeted AOE friendly-only transform (e.g. 异变 / 风暴聚合器 / 升腾 / 绝境贿赂)
        if scope == "AOE_FRIENDLY_MINIONS":
            if "为每个玩家召唤" in text:
                caster.board = min(7, caster.board + 2)
                opponent.board = min(7, opponent.board + 2)
            if yogg.alive:
                _kill_yogg(caster, yogg)
                caster.board = min(7, caster.board + 1)
                return make_log(
                    f"（非指向·己方全体）友方随从集体变形成为「{outcome}」，尤格也跟着变身谢幕！",
                    "变形谢幕",
                    "chaos",
                )
            return make_log(
                f"（非指向·己方全体）将友方随从全部变形成为「{outcome}」。",
                "友方变形",
                "good",
            )

        # 2c. Untargeted AOE all-minions transform (e.g. 群体变形 / 鱼人之灾祸 / 异变轮转 / 恋旧风潮)
        if scope == "AOE_ALL_MINIONS":
            if yogg.alive:
                _kill_yogg(caster, yogg)
                caster.board = min(7, caster.board + 1)
                return make_log(
                    f"（非指向·全场）所有随从统一变形成为「{outcome}」，尤格变身离场，电影谢幕！",
                    "变形谢幕",
                    "chaos",
                )
            return make_log(
                f"（非指向·全场）全场随从统一变形成为「{outcome}」！",
                "全场变形",
                "chaos",
            )

        # 2d. Targeted single-minion transform (strictly constrained to legal scope!)
        target = _pick_entity(scope, caster, opponent, yogg, rng)
        if target is None:
            return make_log(
                "场上没有符合条件的合法变形目标，法术空放。",
                "目标落空",
                "neutral",
            )
        if target == "yogg":
            _kill_yogg(caster, yogg)
            caster.board = min(7, caster.board + 1)
            prefix = "（仅限友方）" if scope == "FRIENDLY_MINION" else ""
            return make_log(
                f"{prefix}精准指向自己——尤格-萨隆被变形成为「{outcome}」，电影提前谢幕！",
                "变形谢幕",
                "chaos",
            )
        if target == "enemy_minion":
            return make_log(
                f"指向 {opponent.name} 的随从，将其变形成为「{outcome}」。",
                "变形单解",
                "good",
            )
        prefix = "（仅限友方）" if scope == "FRIENDLY_MINION" else ""
        return make_log(
            f"{prefix}指向 {caster.name} 的友方随从，将其变形成为「{outcome}」。",
            "友方变形",
            "neutral" if "增加" in outcome or "拉格纳罗斯" in outcome or "传说" in outcome else "bad",
        )

    # ------------------------------------------------------------------
    # 3. Single / targeted / random Destroy spells (honoring side restrictions!)
    # ------------------------------------------------------------------
    destroy_clause = _find_clause(
        clauses,
        lambda c: "消灭" in c and "每消灭" not in c and "荣誉消灭" not in c and "被消灭" not in c,
    )
    if destroy_clause and "消灭" in destroy_clause and "每消灭" not in destroy_clause and "荣誉消灭" not in destroy_clause:
        scope = infer_spell_target_scope(destroy_clause, default="ANY_MINION")
        # Detect secondary compound effects (e.g. 轰炸 deals 3 dmg to enemy hero; 灵魂虹吸/黑暗契约 heals hero; 牺牲魔典 AOE)
        extra_notes: List[str] = []
        enemy_hero_dmg_m = re.search(r"对敌方英雄造成\$?([一二两三四五六七八九十\d]+)点?伤害", text)
        self_hero_dmg_m = re.search(r"对你的英雄造成\$?([一二两三四五六七八九十\d]+)点?伤害", text)
        self_heal_m = re.search(r"为你的英雄恢复#?([一二两三四五六七八九十\d]+)点生命值", text)
        aoe_enemy_m = re.search(r"对所有敌方随从造成\$?([一二两三四五六七八九十\d]+)点?伤害", text)

        if scope == "AOE_ENEMY_MINIONS":
            cleared = opponent.board
            opponent.board = 0
            return make_log(
                f"（非指向·仅敌方）一口气清空 {opponent.name} 场上 {cleared} 个随从！" if cleared else "（非指向·仅敌方）对手原本就空场，挥了个寂寞。",
                "清敌方场" if cleared else "目标落空",
                "good" if cleared else "neutral",
            )

        target = _pick_entity(scope, caster, opponent, yogg, rng)
        if target is None:
            # Even if destroy fizzles on random enemy minion, secondary enemy hero damage on 轰炸 still resolves!
            if scope == "RANDOM_ENEMY_MINIONS" and enemy_hero_dmg_m:
                ed = _parse_num(enemy_hero_dmg_m.group(1), 3)
                opponent.take_damage(ed)
                caster.dmg_dealt += ed
                return make_log(
                    f"（非指向·仅敌方）对手空场无怪可炸，但直击 {opponent.name} 英雄 {ed} 点伤害！",
                    "直击敌脸",
                    "good",
                )
            side_hint = "敌方" if "ENEMY" in scope else ("友方" if "FRIENDLY" in scope else "场上")
            return make_log(f"{side_hint}没有合法随从目标，法术原地哑火。", "目标落空", "neutral")

        # Apply secondary compound effects when primary target exists
        if enemy_hero_dmg_m:
            ed = _parse_num(enemy_hero_dmg_m.group(1), 3)
            opponent.take_damage(ed)
            caster.dmg_dealt += ed
            extra_notes.append(f"顺带直击 {opponent.name} {ed} 血")
        if self_hero_dmg_m:
            sd = _parse_num(self_hero_dmg_m.group(1), 3)
            caster.take_damage(sd)
            caster.self_dmg += sd
            extra_notes.append(f"自损 {sd} 血")
        if self_heal_m:
            sh = _parse_num(self_heal_m.group(1), 3)
            act = caster.heal(sh)
            caster.healed += act
            extra_notes.append(f"为 {caster.name} 回 {act} 血")
        if aoe_enemy_m and opponent.board > 0:
            opponent.board = max(0, opponent.board - 1)
            extra_notes.append("并扫荡敌方随从")
        suffix = ("，" + "、".join(extra_notes)) if extra_notes else ""

        if target == "yogg":
            _kill_yogg(caster, yogg)
            prefix = "（仅限友方）" if scope == "FRIENDLY_MINION" else ""
            return make_log(
                f"{prefix}精准指向自己——尤格-萨隆惨遭当场处决{suffix}，电影提前谢幕！",
                "自爆谢幕",
                "chaos",
            )
        if target == "enemy_minion":
            opponent.board = max(0, opponent.board - 1)
            mode = (
                "（非指向·随机敌方）"
                if scope == "RANDOM_ENEMY_MINIONS"
                else ("（仅限敌方随从）" if scope == "ENEMY_MINION" else "")
            )
            return make_log(
                f"{mode}解决掉 {opponent.name} 的一个随从{suffix}。",
                "单解",
                "good",
            )
        caster.board = max(1 if yogg.alive else 0, caster.board - 1)
        prefix = "（仅限友方）" if scope == "FRIENDLY_MINION" else ""
        return make_log(
            f"{prefix}献祭了 {caster.name} 的一个友方随从{suffix}。",
            "献祭友军" if scope == "FRIENDLY_MINION" else "友军误伤",
            "neutral" if (scope == "FRIENDLY_MINION" and extra_notes) else "bad",
        )

    # ------------------------------------------------------------------
    # 4. Mind control (steal enemy minion) & Return-to-hand (bounce)
    # ------------------------------------------------------------------
    if "控制权" in text:
        if opponent.board <= 0:
            return make_log("（仅限敌方随从）对手场上没有随从可偷，法术空放。", "目标落空", "neutral")
        opponent.board -= 1
        caster.board = min(7, caster.board + 1)
        return make_log(
            f"（仅限敌方随从）当场拐跑 {opponent.name} 的一个随从为自己效力！",
            "牛头人战法",
            "good",
        )

    bounce_clause = _find_clause(clauses, lambda c: "移回" in c and "本牌" not in c and "将其移回" not in c)
    if bounce_clause and "移回" in bounce_clause and "本牌" not in bounce_clause and "死亡的" not in bounce_clause:
        scope = infer_spell_target_scope(bounce_clause, default="ANY_MINION")
        if scope == "AOE_FRIENDLY_MINIONS":
            bounced = caster.board
            if yogg.alive:
                _kill_yogg(caster, yogg)
                caster.board = 0
                caster.hand = min(10, caster.hand + max(1, bounced))
                return make_log(
                    "（非指向·己方全体）把所有友方随从连同尤格-萨隆一起弹回手牌，电影提前谢幕！",
                    "回手谢幕",
                    "chaos",
                )
        target = _pick_entity(scope, caster, opponent, yogg, rng)
        if target is None:
            return make_log("场上没有可移回手牌的合法随从，法术空放。", "目标落空", "neutral")
        if target == "yogg":
            _kill_yogg(caster, yogg)
            caster.hand = min(10, caster.hand + 1)
            return make_log(
                "精准指向自己——把尤格-萨隆直接弹回手牌，电影提前谢幕！",
                "回手谢幕",
                "chaos",
            )
        if target == "enemy_minion":
            opponent.board = max(0, opponent.board - 1)
            opponent.hand = min(10, opponent.hand + 1)
            return make_log(
                f"（仅限敌方随从）把 {opponent.name} 的一个随从闷回手牌！",
                "闷棍控场",
                "good",
            )
        caster.board = max(1 if yogg.alive else 0, caster.board - 1)
        caster.hand = min(10, caster.hand + 1)
        return make_log(
            f"把 {caster.name} 的一个友方随从弹回手牌。",
            "友军回手",
            "neutral",
        )

    # ------------------------------------------------------------------
    # 5. Healing-first check for spells whose primary clause heals self hero (e.g. 烂苹果)
    # ------------------------------------------------------------------
    first_clause = clauses[0] if clauses else text
    if (
        _HEAL_RE.search(first_clause)
        and not _DMG_RE.search(first_clause)
        and ("在下" in text or "下个回合" in text or not _DMG_RE.search(text))
    ):
        return _resolve_heal_spell(
            first_clause, text, caster, opponent, yogg, rng, make_log
        )

    # ------------------------------------------------------------------
    # 6. Damage spells (strictly enforcing target scope & Yogg 5 HP!)
    # ------------------------------------------------------------------
    dmg_clause = _find_clause(clauses, lambda c: bool(_DMG_RE.search(c)))
    dmg_match = _DMG_RE.search(dmg_clause)
    if dmg_match:
        dmg = _parse_num(dmg_match.group(1), default=3, cap=25)

        # Special: summon-from-hand & damage the summoned minion (e.g. 化工泄漏)
        if "手牌中召唤" in text and "对其造成" in text:
            caster.board = min(7, caster.board + 1)
            if caster.hand > 0:
                caster.hand -= 1
            return make_log(
                f"（非指向）从 {caster.name} 手牌拉出一个大哥站场，并顺手劈了它 {dmg} 伤。",
                "拉怪自伤",
                "chaos",
            )

        scope = infer_spell_target_scope(dmg_clause, default="ANY_CHAR")
        # Secondary friendly heal on compound damage spells (神圣新星 / 月亮井 / 吸取生命 / 神圣之火 / 吸血)
        heal_after = re.search(r"为(?:你的英雄|所有友方角色)恢复#?([一二两三四五六七八九十\d]+)点生命值", text)
        is_lifesteal = "LIFESTEAL" in spell.mechanics or "吸血" in text

        def apply_damage_heal(dealt: int, allow_compound: bool = True) -> str:
            if allow_compound and heal_after:
                hv = _parse_num(heal_after.group(1), 2)
                act = caster.heal(hv)
                caster.healed += act
                if "所有友方角色" in text:
                    yogg.heal(hv)
                return f"，并顺手为 {caster.name} 回复 {act} 血"
            if is_lifesteal and dealt > 0:
                act = caster.heal(dealt)
                caster.healed += act
                if act > 0:
                    return f"（吸血回 {act} 血）"
            return ""

        # 6a. Untargeted fixed hero damage (心灵震爆 / 亡者复生 / 针灸)
        if scope == "ENEMY_HERO":
            opponent.take_damage(dmg)
            caster.dmg_dealt += dmg
            heal_bonus = apply_damage_heal(dmg)
            return make_log(
                f"（非指向·敌方英雄）直击 {opponent.name} 脸部造成 {dmg} 点伤害{heal_bonus}！",
                "直击敌脸",
                "good",
            )
        if scope == "SELF_HERO":
            caster.take_damage(dmg)
            caster.self_dmg += dmg
            draw_m = _DRAW_RE.search(text)
            draw_note = ""
            if draw_m:
                drawn, _, fat = caster.draw_cards(_parse_num(draw_m.group(1), 1, cap=6))
                caster.self_dmg += fat
                draw_note = f"并抽 {drawn} 张牌"
            return make_log(
                f"（非指向·己方英雄）反噬 {caster.name} 英雄 {dmg} 点伤害{draw_note}！",
                "自残施法",
                "bad",
            )
        if scope == "BOTH_HEROES":
            opponent.take_damage(dmg)
            caster.take_damage(dmg)
            caster.dmg_dealt += dmg
            caster.self_dmg += dmg
            return make_log(
                f"（非指向·双方英雄）平等打击！双方英雄各吃 {dmg} 点伤害！",
                "双方掉血",
                "chaos",
            )

        # 6b. Untargeted AOE damage
        if scope == "AOE_ENEMY_MINIONS":
            if opponent.board <= 0:
                heal_bonus = apply_damage_heal(0, allow_compound=True)
                return make_log(
                    f"（非指向·仅敌方随从）敌方空场，{dmg} 伤 AOE 打了空气{heal_bonus}。",
                    "空放 AOE",
                    "neutral",
                )
            hit_cnt = opponent.board
            cleared = min(opponent.board, 1 if dmg < 4 else opponent.board)
            opponent.board -= cleared
            heal_bonus = apply_damage_heal(dmg * hit_cnt)
            return make_log(
                f"（非指向·仅敌方随从）横扫敌方随从造成 {dmg} 伤，清掉 {cleared} 怪{heal_bonus}！",
                "敌方清场",
                "good",
            )
        if scope == "AOE_ALL_ENEMIES":
            hit_cnt = 1 + opponent.board
            opponent.take_damage(dmg)
            caster.dmg_dealt += dmg
            cleared = min(opponent.board, 1 if dmg < 4 else opponent.board)
            opponent.board -= cleared
            heal_bonus = apply_damage_heal(dmg * hit_cnt)
            cl_str = f"并清掉 {cleared} 怪" if cleared else ""
            return make_log(
                f"（非指向·所有敌人）横扫敌阵！砸了 {opponent.name} {dmg} 血{cl_str}{heal_bonus}！",
                "敌方 AOE",
                "good",
            )
        if scope == "AOE_ALL_CHARS":
            opponent.take_damage(dmg)
            caster.take_damage(dmg)
            caster.dmg_dealt += dmg
            caster.self_dmg += dmg
            if dmg >= 4:
                opponent.board = max(0, opponent.board - 1)
            if yogg.take_damage(dmg):
                caster.board = max(0, caster.board - 1)
                return make_log(
                    f"（非指向·全场角色）无差别轰炸各吃 {dmg} 伤，尤格-萨隆当场阵亡，电影谢幕！",
                    "清场退场",
                    "chaos",
                )
            return make_log(
                f"（非指向·全场角色）无差别轰炸！双方各吃 {dmg} 伤（尤格剩 {yogg.hp}/{yogg.max_hp} 血）！",
                "全场轰炸",
                "chaos",
            )
        if scope == "AOE_ALL_MINIONS":
            opponent.board = max(0, opponent.board - (1 if dmg < 5 else opponent.board))
            if yogg.take_damage(dmg):
                caster.board = max(0, caster.board - 1)
                return make_log(
                    f"（非指向·全场随从）全场随从各吃 {dmg} 伤，尤格-萨隆血量归零退场，电影谢幕！",
                    "清场退场",
                    "chaos",
                )
            return make_log(
                f"（非指向·全场随从）全场随从挨了 {dmg} 伤（尤格剩 {yogg.hp}/{yogg.max_hp} 血）。",
                "随从 AOE",
                "neutral",
            )
        if scope == "AOE_FRIENDLY_MINIONS":
            if yogg.take_damage(dmg):
                caster.board = max(0, caster.board - 1)
                return make_log(
                    f"（非指向·己方随从）友方随从各吃 {dmg} 伤，尤格-萨隆惨遭炸死谢幕！",
                    "自爆谢幕",
                    "chaos",
                )
            return make_log(
                f"（非指向·己方随从）误炸友方随从 {dmg} 伤（尤格剩 {yogg.hp}/{yogg.max_hp} 血）。",
                "友军误伤",
                "bad",
            )

        # 6c. Untargeted random-distribution / missiles (strictly respecting enemy-only vs all!)
        if scope == "RANDOM_ENEMY_MINIONS":
            if opponent.board <= 0:
                return make_log(
                    f"（非指向·仅敌方随从）敌方空场，{dmg} 点随机伤害无目标可砸。",
                    "目标落空",
                    "neutral",
                )
            kills = min(opponent.board, max(1, dmg // 3))
            opponent.board -= kills
            heal_bonus = apply_damage_heal(dmg)
            return make_log(
                f"（非指向·仅敌方随从）{dmg} 点弹幕精准扫射敌方随从，击杀 {kills} 怪{heal_bonus}！",
                "敌方弹幕",
                "good",
            )
        if scope == "RANDOM_ENEMIES":
            to_face = dmg if opponent.board == 0 else rng.randint(max(1, dmg // 3), dmg)
            opponent.take_damage(to_face)
            caster.dmg_dealt += to_face
            killed_m = 1 if (opponent.board > 0 and dmg - to_face >= 3) else 0
            opponent.board -= killed_m
            heal_bonus = apply_damage_heal(dmg)
            extra = "并带走 1 个随从" if killed_m else ""
            return make_log(
                f"（非指向·仅敌方）{dmg} 点随机伤害扫射敌阵，命中 {opponent.name} 脸部 {to_face} 伤{extra}{heal_bonus}！",
                "弹幕糊脸",
                "good",
            )
        if scope in {"RANDOM_ALL_CHARS", "RANDOM_ALL_MINIONS"}:
            if scope == "RANDOM_ALL_MINIONS":
                y_hit = rng.randint(0, max(1, dmg // 2)) if yogg.alive else 0
                if opponent.board > 0 and dmg >= 3:
                    opponent.board -= 1
                if y_hit > 0 and yogg.take_damage(y_hit):
                    caster.board = max(0, caster.board - 1)
                    return make_log(
                        f"（非指向·全场随从弹幕）漫天弹幕把尤格-萨隆活活砸死，电影提前谢幕！",
                        "自爆谢幕",
                        "chaos",
                    )
                return make_log(
                    f"（非指向·全场随从弹幕）{dmg} 点伤害在双方随从间乱飞一通！",
                    "弹幕狂欢",
                    "chaos",
                )
            e_hit = rng.randint(1, max(1, dmg - 1)) if dmg > 1 else rng.randint(0, 1)
            s_hit = max(0, dmg - e_hit)
            opponent.take_damage(e_hit)
            caster.take_damage(s_hit)
            caster.dmg_dealt += e_hit
            caster.self_dmg += s_hit
            return make_log(
                f"（非指向·全场角色弹幕）砸了 {opponent.name} {e_hit} 血，反伤自己 {s_hit} 血！",
                "弹幕狂欢",
                "chaos",
            )

        # 6d. Targeted single-entity damage (strictly sampled from legal entity pool!)
        target = _pick_entity(scope, caster, opponent, yogg, rng)
        if target is None:
            side_hint = "敌方" if "ENEMY" in scope else ("友方" if "FRIENDLY" in scope else "场上")
            return make_log(f"{side_hint}没有合法随从目标，{dmg} 伤法术空放。", "目标落空", "neutral")

        heal_bonus = apply_damage_heal(dmg)

        if target == "enemy_hero":
            opponent.take_damage(dmg)
            caster.dmg_dealt += dmg
            tag = "暴击糊脸" if dmg >= 6 else "直伤打脸"
            return make_log(
                f"精准砸在 {opponent.name} 脸上，造成 {dmg} 点伤害{heal_bonus}！",
                tag,
                "good",
            )
        if target == "self_hero":
            caster.take_damage(dmg)
            caster.self_dmg += dmg
            tag = "大脸接炮" if dmg >= 6 else "反手砸己"
            return make_log(
                f"拐弯砸向自己！{caster.name} 惨吃 {dmg} 点伤害{heal_bonus}！",
                tag,
                "bad",
            )
        if target == "enemy_minion":
            killed = dmg >= 3 or rng.random() < 0.65
            if killed:
                opponent.board = max(0, opponent.board - 1)
            scope_hint = "（仅限敌方随从）" if scope == "ENEMY_MINION" else ""
            verdict = "当场击杀" if killed else "打残目标"
            return make_log(
                f"{scope_hint}命中 {opponent.name} 的一个随从造成 {dmg} 伤（{verdict}）{heal_bonus}。",
                "指向解场",
                "good",
            )
        if target == "yogg":
            if yogg.take_damage(dmg):
                caster.board = max(0, caster.board - 1)
                return make_log(
                    f"拐弯轰在尤格-萨隆身上（{dmg} 伤，0/{yogg.max_hp} 血），古神当场阵亡谢幕！",
                    "自爆谢幕",
                    "chaos",
                )
            return make_log(
                f"拐弯砸中尤格-萨隆（{dmg} 伤，剩余 {yogg.hp}/{yogg.max_hp} 血）{heal_bonus}！",
                "误伤古神",
                "bad",
            )
        # friendly_minion
        if dmg >= 4:
            caster.board = max(1 if yogg.alive else 0, caster.board - 1)
        return make_log(
            f"砸在了 {caster.name} 的友方随从身上（{dmg} 伤）{heal_bonus}。",
            "友军误伤",
            "bad",
        )

    # ------------------------------------------------------------------
    # 7. Healing spells (strictly enforcing friendly / self / minion / AOE!)
    # ------------------------------------------------------------------
    heal_clause = _find_clause(clauses, lambda c: bool(_HEAL_RE.search(c)))
    if _HEAL_RE.search(heal_clause):
        return _resolve_heal_spell(heal_clause, text, caster, opponent, yogg, rng, make_log)

    # ------------------------------------------------------------------
    # 8. Armor / Draw / Discard / Summon / Freeze / Silence / Weapon / Resource / Buff
    # ------------------------------------------------------------------
    armor_match = _ARMOR_RE.search(text)
    if armor_match:
        armor = _parse_num(armor_match.group(1), default=4, cap=12)
        caster.armor += armor
        return make_log(
            f"（非指向）{caster.name} 获得 {armor} 点护甲，安全感提升。",
            "叠甲",
            "good",
        )

    draw_match = _DRAW_RE.search(text)
    if draw_match and not _BUFF_RE.search(first_clause):
        cnt = _parse_num(draw_match.group(1), default=1, cap=6)
        drawn, burned, fat_dmg = caster.draw_cards(cnt)
        caster.self_dmg += fat_dmg
        if fat_dmg > 0:
            return make_log(
                f"（非指向）牌库抽干！{caster.name} 惨吃 {fat_dmg} 点疲劳伤害！",
                "疲劳抽死",
                "bad",
            )
        if burned > 0:
            return make_log(
                f"（非指向）抽 {drawn} 张、爆掉 {burned} 张关键牌，心在滴血！",
                "爆牌",
                "bad",
            )
        return make_log(f"（非指向）{caster.name} 稳稳补充 {drawn} 张手牌。", "过牌", "good")

    if "弃掉" in text:
        lost = min(caster.hand, 2)
        caster.hand -= lost
        return make_log(
            f"（非指向）随手把 {caster.name} 的 {lost} 张手牌扔进了垃圾桶。",
            "弃牌",
            "bad",
        )

    if "召唤" in text and "手牌中的" not in text:
        caster.board = min(7, caster.board + 1)
        return make_log(
            f"（非指向）为 {caster.name} 召唤援军撑场（场上 {caster.board} 怪）。",
            "铺场",
            "good",
        )

    if "冻结" in text:
        fr_clause = _find_clause(clauses, lambda c: "冻结" in c)
        scope = infer_spell_target_scope(fr_clause, default="ANY_CHAR")
        if scope in {"AOE_ENEMY_MINIONS", "AOE_ALL_ENEMIES", "RANDOM_ENEMY_MINIONS"}:
            return make_log(
                f"（非指向·仅敌方）寒气爆发，将 {opponent.name} 的随从全冻成冰雕！",
                "冰冻控场",
                "good",
            )
        if scope in {"AOE_ALL_MINIONS", "AOE_ALL_CHARS"}:
            return make_log("（非指向·全场）寒霜席卷，全场集体被冻成冰雕！", "全场冰冻", "chaos")
        target = _pick_entity(scope, caster, opponent, yogg, rng)
        if target is None:
            return make_log("场上没有可冻结的合法目标，寒气扑了个空。", "目标落空", "neutral")
        if target in {"enemy_hero", "enemy_minion"}:
            who = f"{opponent.name} 的英雄" if target == "enemy_hero" else f"{opponent.name} 的随从"
            prefix = "（仅限敌方）" if scope in {"ENEMY_CHAR", "ENEMY_MINION"} else ""
            return make_log(f"{prefix}寒气命中，将{who}冻成了冰雕。", "冰冻控场", "good")
        who = "尤格-萨隆" if target == "yogg" else (f"{caster.name} 自己" if target == "self_hero" else f"{caster.name} 的友方随从")
        return make_log(f"寒气拐弯冻住了 {who}，场面一度很尴尬。", "误冻自己", "bad")

    if "沉默" in text:
        si_clause = _find_clause(clauses, lambda c: "沉默" in c)
        scope = infer_spell_target_scope(si_clause, default="ANY_MINION")
        if scope == "AOE_ENEMY_MINIONS":
            return make_log(
                f"（非指向·仅敌方）一记群体净化抹平 {opponent.name} 全场随从特效！",
                "敌方沉默",
                "good",
            )
        target = _pick_entity(scope, caster, opponent, yogg, rng)
        if target is None:
            return make_log("场上没有可沉默的合法随从，法术空放。", "目标落空", "neutral")
        if target == "enemy_minion":
            return make_log(f"精准沉默了 {opponent.name} 的一个随从。", "沉默控场", "good")
        if target == "yogg":
            return make_log("一记沉默甩在尤格-萨隆自己脸上（但不妨碍继续演电影）！", "沉默自己", "chaos")
        return make_log(f"随手沉默了 {caster.name} 的一个友方随从。", "友军沉默", "bad")

    if "武器" in text:
        swing = rng.randint(2, 4)
        opponent.take_damage(swing)
        caster.dmg_dealt += swing
        return make_log(
            f"（非指向）给 {caster.name} 塞了把武器顺手砍了 {opponent.name} {swing} 血！",
            "提刀砍脸",
            "good",
        )

    buff_m = _BUFF_RE.search(text)
    if buff_m:
        ba, bh = int(buff_m.group(1)), int(buff_m.group(2))
        if "手牌中" in text or "牌库中" in text:
            return make_log(
                f"（非指向）给 {caster.name} 手牌/牌库中的随从集体贴上 +{ba}/+{bh} 强化！",
                "手牌Buff",
                "good",
            )
        bf_clause = _find_clause(clauses, lambda c: bool(_BUFF_RE.search(c)))
        scope = infer_spell_target_scope(bf_clause, default="ANY_MINION")
        if scope == "AOE_FRIENDLY_MINIONS":
            yogg.buff(bh)
            return make_log(
                f"（非指向·己方全体）全军强化 +{ba}/+{bh}（尤格升至 {yogg.hp}/{yogg.max_hp} 血）！",
                "全体Buff",
                "good",
            )
        if scope == "AOE_ALL_MINIONS":
            yogg.buff(bh)
            return make_log(f"（非指向·全场随从）双方随从统一获得 +{ba}/+{bh}！", "全场Buff", "chaos")
        target = _pick_entity(scope, caster, opponent, yogg, rng)
        if target is None:
            return make_log("场上没有可强化的合法随从，Buff 空放。", "目标落空", "neutral")
        if target == "yogg":
            yogg.buff(bh)
            return make_log(
                f"给尤格-萨隆自己贴上 +{ba}/+{bh}（血量增至 {yogg.hp}/{yogg.max_hp}）！",
                "强化古神",
                "good",
            )
        if target == "friendly_minion":
            return make_log(f"给 {caster.name} 的友方随从贴上 +{ba}/+{bh} 强力强化！", "贴Buff", "good")
        return make_log(
            f"内鬼操作！反手给 {opponent.name} 的随从贴了 +{ba}/+{bh}！",
            "资敌Buff",
            "bad",
        )

    if "发现" in text or "置入" in text or "复制" in text or "获取" in text:
        if caster.hand < 10:
            caster.hand += 1
            return make_log(
                f"（非指向）随机变出一张神秘资源塞进 {caster.name} 手里（手牌 {caster.hand}）。",
                "补资源",
                "good",
            )
        return make_log(
            f"（非指向）{caster.name} 手牌已满 10 张，衍生牌当场化作青烟！",
            "爆衍生",
            "bad",
        )

    if "法力值消耗" in text:
        return make_log(
            "（非指向）古神给手牌疯狂洗牌改费，谁也不知道下回合能打出什么。",
            "魔改费用",
            "chaos",
        )

    return make_log(
        "（非指向）触发了一段古神才能看懂的神秘特效，全场陷入短暂沉默。",
        "古神整活",
        "neutral",
    )


def _resolve_heal_spell(
    heal_clause: str,
    full_text: str,
    caster: _SideState,
    opponent: _SideState,
    yogg: _YoggState,
    rng: random.Random,
    make_log,
) -> YoggCastLog:
    m = _HEAL_RE.search(heal_clause)
    heal = _parse_num(m.group(1), default=4, cap=16) if m else 4

    # Special compound heal: 联结治疗 ("为你的英雄和一个随从恢复5点生命值")
    if "你的英雄和一个随从" in heal_clause or "你的英雄和" in heal_clause:
        actual = caster.heal(heal)
        caster.healed += actual
        yogg.heal(heal)
        return make_log(
            f"圣光照耀 {caster.name}（恢复 {actual} 血）并顺手奶了一口场上随从。",
            "联结治疗",
            "good",
        )

    scope = infer_spell_target_scope(heal_clause, default="ANY_CHAR")

    if scope in {"SELF_HERO", "AOE_ALL_FRIENDLIES", "RANDOM_FRIENDLY_CHARS"}:
        actual = caster.heal(heal)
        caster.healed += actual
        if scope != "SELF_HERO":
            yogg.heal(heal)
        mode = "（非指向·仅己方）" if scope != "SELF_HERO" else "（非指向·己方英雄）"
        detail = f"恢复 {actual} 点生命值。" if actual > 0 else f"溢出 {heal} 点治疗（已满血）。"
        return make_log(f"{mode}圣光照耀 {caster.name}，{detail}", "奶自己", "good" if actual > 0 else "neutral")

    if scope == "BOTH_HEROES":
        a1 = caster.heal(heal)
        a2 = opponent.heal(heal)
        caster.healed += a1
        return make_log(
            f"（非指向·双方英雄）雨露均沾！{caster.name} 回 {a1} 血，{opponent.name} 也回 {a2} 血。",
            "双方回血",
            "neutral",
        )

    if scope == "AOE_ALL_CHARS":
        a1 = caster.heal(heal)
        a2 = opponent.heal(heal)
        caster.healed += a1
        yogg.heal(heal)
        return make_log(
            f"（非指向·全场角色）全场回春！{caster.name} 回 {a1} 血，{opponent.name} 回 {a2} 血。",
            "全场回血",
            "neutral",
        )

    if scope in {"AOE_ALL_MINIONS", "AOE_FRIENDLY_MINIONS"}:
        yh = yogg.heal(heal)
        note = f"（尤格回 {yh} 血至 {yogg.hp}/{yogg.max_hp}）" if yh > 0 else "（英雄血量无变化）"
        return make_log(f"（非指向·仅随从）为场上随从恢复 {heal} 点生命值{note}。", "随从治疗", "neutral")

    target = _pick_entity(scope, caster, opponent, yogg, rng)
    if target is None:
        return make_log("场上没有可治疗的合法目标，圣光落空。", "目标落空", "neutral")

    prefix = "（仅限友方）" if scope in {"FRIENDLY_CHAR", "FRIENDLY_MINION"} else ""
    if target == "self_hero":
        actual = caster.heal(heal)
        caster.healed += actual
        detail = f"恢复 {actual} 点生命值。" if actual > 0 else f"溢出 {heal} 点治疗（已满血）。"
        return make_log(f"{prefix}圣光照耀 {caster.name}，{detail}", "奶自己", "good" if actual > 0 else "neutral")
    if target == "enemy_hero":
        actual = opponent.heal(heal)
        if actual <= 0:
            return make_log(f"圣光误照 {opponent.name}（对手已满血，无事发生）。", "满血空奶", "neutral")
        return make_log(f"叛变奶了 {opponent.name} {actual} 口血，血压拉满！", "资敌回血", "bad")
    if target == "yogg":
        yh = yogg.heal(heal)
        return make_log(
            f"{prefix}顺手奶了尤格-萨隆一口（当前 {yogg.hp}/{yogg.max_hp} 血）。",
            "治疗古神",
            "good" if yh > 0 else "neutral",
        )
    if target == "friendly_minion":
        return make_log(f"{prefix}给 {caster.name} 的友方随从恢复 {heal} 点生命值。", "治疗友军", "good")
    return make_log(f"顺手奶了 {opponent.name} 的敌方随从 {heal} 血，略微资敌。", "资敌回血", "bad")


def _mvp_priority(log: YoggCastLog, someone_died: bool) -> int:
    if someone_died:
        return 100
    if log.tag in {"清场谢幕", "自爆谢幕", "变形谢幕", "回手谢幕", "星界清空", "乱斗胜出"}:
        return 75
    if log.tag in {"暴击糊脸", "大脸接炮", "全场轰炸", "弹幕狂欢", "疲劳抽死", "牛头人战法"}:
        return 60
    if log.tag in {"敌方 AOE", "敌方清场", "弹幕糊脸", "直伤打脸", "直击敌脸", "反手砸己", "提刀砍脸", "资敌回血", "爆牌"}:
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
    yogg = _YoggState(alive=True, hp=5, max_hp=5)

    logs: List[YoggCastLog] = []
    ended_early = False
    end_reason = "全部法术施放完毕，平安散场。"

    for idx in range(1, count + 1):
        spell = _pick_yogg_spell(spells, action_spells, r, action_bias=0.76)
        log = _cast_one_spell(spell, caster, enemy, yogg, r, f"#{idx}", idx)
        logs.append(log)
        if caster.hp <= 0:
            ended_early = True
            end_reason = f"第 {idx} 个法术《{spell.name}》把施法者送走，电影提前谢幕！"
            break
        if enemy.hp <= 0:
            ended_early = True
            end_reason = f"第 {idx} 个法术《{spell.name}》将对手当场轰杀，完美散场！"
            break
        if not yogg.alive:
            ended_early = True
            end_reason = f"第 {idx} 个法术《{spell.name}》让尤格-萨隆提前退场，电影谢幕！"
            break

    if caster.hp <= 0:
        verdict = "古神亲手把导演送进了太平间，这就是赞美尤格萨隆的代价！"
    elif enemy.hp <= 0:
        verdict = "影帝级尤格萨隆！单卡清账带走对面，建议立刻赞美古神！"
    elif not yogg.alive and len(logs) <= 3:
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
            yogg = _YoggState(alive=True, hp=5, max_hp=5)
            burst = r.randint(2, 3)
            for _ in range(burst):
                step_no += 1
                spell = _pick_yogg_spell(spells, action_spells, r, action_bias=0.84)
                log = _cast_one_spell(spell, actor_side, target_side, yogg, r, code, step_no)
                logs.append(log)

                someone_died = p1.hp <= 0 or p2.hp <= 0
                chaos_score = _mvp_priority(log, someone_died)
                if chaos_score >= max_chaos_score:
                    max_chaos_score = chaos_score
                    mvp_line = f"第 {step_no} 幕 · {actor_side.name} 的《{spell.name}》：{log.summary}"

                if someone_died or not yogg.alive:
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
