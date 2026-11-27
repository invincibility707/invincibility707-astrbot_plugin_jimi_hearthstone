import re
from typing import TYPE_CHECKING, Dict, List

if TYPE_CHECKING:
    from .hearthstone_data import Card


_PRINTING = re.compile(r"^(?:(?:CORE|VAN|WON)_)+")
_SUFFIX = re.compile(r"(?:[a-d]\d*|t\d*[a-d]?)")
_CARD_TYPES = {"MINION", "SPELL", "WEAPON", "LOCATION", "HERO", "HERO_POWER"}

# HearthstoneJSON does not declare most token links. These known exceptions use
# unrelated IDs or expose extra copies of the same visual choice.
_EXPLICIT = {
    "NEW1_031": ("NEW1_032", "NEW1_033", "NEW1_034"),
    "EX1_165": ("EX1_165a", "EX1_165b"),
    "EX1_556": ("skele21",),
    "EX1_562": ("ds1_whelptoken",),
    "EX1_572": ("DREAM_01", "DREAM_02", "DREAM_03", "DREAM_04", "DREAM_05"),
    "TOY_330": tuple(f"TOY_330t{i}" for i in range(92, 100)),
}


def find_derived_cards(card: "Card", catalog: Dict[int, "Card"]) -> List["Card"]:
    root = _PRINTING.sub("", card.id)
    original = next((item for item in catalog.values() if item.id == root), card)
    power = catalog.get(card.hero_power)
    explicit = _EXPLICIT.get(root)
    selected = {}
    for item in catalog.values():
        if item.id == card.id or item.card_type not in _CARD_TYPES:
            continue
        if item.id in (card.quest_reward, original.quest_reward) or item is power:
            selected[item.id] = item
            continue
        if explicit is not None:
            if item.id in explicit:
                selected[item.id] = item
            continue
        if item.collectible:
            continue
        if item.id.startswith(card.id) and _SUFFIX.fullmatch(item.id[len(card.id) :]):
            selected[item.id] = item
        elif item.id.startswith(root) and _SUFFIX.fullmatch(item.id[len(root) :]):
            selected[item.id] = item

    seen = set()
    result = []
    # Prefer tokens from the same printing if both the original and reprint
    # contain matching IDs. Preserve distinct in-game forms of the same name.
    for item in sorted(
        selected.values(), key=lambda item: (not item.id.startswith(card.id), item.id)
    ):
        key = _PRINTING.sub("", item.id)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result
