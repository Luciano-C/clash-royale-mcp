"""Card helpers: level normalization, card types, deck analysis and copy links."""

# The API reports levels on a per-rarity scale (commons max 16, champions max 6).
# The in-game level is that value shifted so every rarity tops out at 16.
GAME_MAX_LEVEL = 16

# Card id prefixes: 26 troops, 27 buildings, 28 spells, 159 tower troops.
_TYPE_BY_PREFIX = {"26": "troop", "27": "building", "28": "spell"}

# Heuristic list of cards that usually serve as a deck's win condition.
WIN_CONDITIONS = {
    "Hog Rider", "Giant", "Royal Giant", "Golem", "Lava Hound", "Balloon", "X-Bow",
    "Mortar", "Goblin Barrel", "Graveyard", "Miner", "Royal Hogs", "Battle Ram",
    "Ram Rider", "Wall Breakers", "Elixir Golem", "Goblin Giant", "Electro Giant",
    "Three Musketeers", "Goblin Drill", "Skeleton Barrel", "Rune Giant", "Sparky",
    "P.E.K.K.A", "Mega Knight", "Giant Skeleton", "Royal Recruits", "Boss Bandit",
    "Goblinstein", "Suspicious Bush",
}


def card_type(card: dict) -> str:
    return _TYPE_BY_PREFIX.get(str(card["id"])[:2], "other")


def game_level(card: dict) -> int | None:
    if "level" not in card or "maxLevel" not in card:
        return None
    return card["level"] + (GAME_MAX_LEVEL - card["maxLevel"])


# maxEvolutionLevel / evolutionLevel are bitmasks of a card's special forms: the first
# says which forms exist, the second which ones the player has unlocked.
EVOLUTION_BIT = 1
HERO_BIT = 2


def special_forms(card: dict) -> dict:
    """{'evolution': 'unlocked'|'locked', 'hero': ...} for the forms this card has."""
    available = card.get("maxEvolutionLevel", 0)
    unlocked = card.get("evolutionLevel", 0)
    forms = {}
    for name, bit in (("evolution", EVOLUTION_BIT), ("hero", HERO_BIT)):
        if available & bit:
            forms[name] = "unlocked" if unlocked & bit else "locked"
    return forms


def short_label(card: dict) -> str:
    """'Valkyrie (14, evo)' — compact form for battle logs."""
    parts = [str(lvl)] if (lvl := game_level(card)) is not None else []
    unlocked = card.get("evolutionLevel", 0)
    if unlocked & EVOLUTION_BIT:
        parts.append("evo")
    if unlocked & HERO_BIT:
        parts.append("hero")
    return f"{card['name']} ({', '.join(parts)})" if parts else card["name"]


def summarize_card(card: dict) -> dict:
    """Compact, model-friendly view of a card from a player profile."""
    out = {
        "name": card["name"],
        "id": card["id"],
        "rarity": card.get("rarity"),
        "elixir": card.get("elixirCost"),
        "type": card_type(card),
    }
    if (lvl := game_level(card)) is not None:
        out["level"] = lvl
    out.update(special_forms(card))
    if card.get("starLevel"):
        out["star_level"] = card["starLevel"]
    if "count" in card:
        out["copies"] = card["count"]
    return out


def deck_link(card_ids: list[int]) -> str:
    return "https://link.clashroyale.com/deck/en?deck=" + ";".join(str(i) for i in card_ids)


def find_card(name: str, cards: list[dict]) -> dict | None:
    """Forgiving lookup: 'pekka' -> 'P.E.K.K.A', 'log' -> 'The Log', 'ewiz' fails but
    'electro wiz' -> 'Electro Wizard' (unique prefix/substring match)."""
    def key(s: str) -> str:
        s = s.lower().removeprefix("the ")
        return "".join(ch for ch in s if ch.isalnum())

    wanted = key(name)
    if not wanted:
        return None
    for c in cards:
        if key(c["name"]) == wanted:
            return c
    partial = [c for c in cards if wanted in key(c["name"])]
    return partial[0] if len(partial) == 1 else None


def analyze_deck(names: list[str], owned: list[dict], catalog: list[dict]) -> dict:
    resolved, unknown, not_owned = [], [], []
    for name in names:
        card = find_card(name, owned)
        if card is None:
            base = find_card(name, catalog)
            if base is None:
                unknown.append(name)
                continue
            not_owned.append(base["name"])
            card = base
        resolved.append(card)

    costs = [c["elixirCost"] for c in resolved if c.get("elixirCost") is not None]
    levels = [lvl for c in resolved if c["name"] not in not_owned and (lvl := game_level(c)) is not None]
    types: dict[str, int] = {}
    for c in resolved:
        types[card_type(c)] = types.get(card_type(c), 0) + 1

    result = {
        "cards": [summarize_card(c) for c in resolved],
        "card_count": len(resolved),
        "avg_elixir": round(sum(costs) / len(costs), 2) if costs else None,
        "four_card_cycle": sum(sorted(costs)[:4]) if len(costs) >= 4 else None,
        "types": types,
        "win_conditions": [c["name"] for c in resolved if c["name"] in WIN_CONDITIONS],
        "avg_level": round(sum(levels) / len(levels), 2) if levels else None,
        "lowest_level": min(levels) if levels else None,
        "link": deck_link([c["id"] for c in resolved]),
    }
    if len(resolved) != 8:
        result["warning"] = f"A deck needs 8 cards; this has {len(resolved)}."
    if not_owned:
        result["not_owned"] = not_owned
    if unknown:
        result["unknown_cards"] = unknown
    return result
