"""Meta analysis: decks played in top players' ranked battles, grouped into archetypes,
and how well a player's collection fits each one."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from . import cards as cr

RANKED_TYPE = "pathOfLegend"
# Decks sharing at least this many of their 8 cards count as the same archetype.
ARCHETYPE_OVERLAP = 6
# Win rates are pulled towards 50% as if each deck had played this many extra games
# (half won), so a 3-0 deck doesn't outrank one that's 60% over 300 games.
WIN_RATE_PRIOR_GAMES = 20


@dataclass
class DeckStats:
    """One exact deck (8 cards, in any order)."""
    games: int = 0
    wins: int = 0
    players: set[str] = field(default_factory=set)
    # Same 8 cards can be slotted differently (which card is the evo, the hero...).
    layouts: Counter = field(default_factory=Counter)

    def layout(self) -> tuple[tuple[int, int], ...]:
        """Most common slot order, as (card id, form bits played) per slot."""
        return self.layouts.most_common(1)[0][0]


@dataclass
class Snapshot:
    decks: dict[frozenset[int], DeckStats]
    battles: int
    players_sampled: int
    first: str | None
    last: str | None


def collect(battle_logs: list[list[dict]], since: str | None = None) -> Snapshot:
    """Every deck played in the logs' ranked battles. A battle between two sampled players
    appears in both logs, so battles are de-duplicated. `since` is a battleTime string
    (e.g. '20261201T000000.000Z'); older battles are skipped."""
    seen: set[tuple] = set()
    decks: dict[frozenset[int], DeckStats] = defaultdict(DeckStats)
    times: list[str] = []
    for log in battle_logs:
        for b in log:
            if b.get("type") != RANKED_TYPE or not b.get("team") or not b.get("opponent"):
                continue
            when = b.get("battleTime", "")
            if since and when < since:
                continue
            team, opp = b["team"][0], b["opponent"][0]
            key = (when, *sorted((team.get("tag", ""), opp.get("tag", ""))))
            if key in seen:
                continue
            seen.add(key)
            times.append(when)
            for me, them in ((team, opp), (opp, team)):
                played = me.get("cards", [])
                if len(played) != 8:
                    continue
                stats = decks[frozenset(c["id"] for c in played)]
                stats.games += 1
                stats.wins += me.get("crowns", 0) > them.get("crowns", 0)
                stats.players.add(me.get("tag", ""))
                stats.layouts[tuple((c["id"], c.get("evolutionLevel", 0)) for c in played)] += 1
    return Snapshot(dict(decks), len(seen), len(battle_logs), min(times, default=None), max(times, default=None))


def archetypes(decks: dict[frozenset[int], DeckStats]) -> list[dict]:
    """Group decks greedily: most played first, each joining the first archetype whose
    main deck shares ARCHETYPE_OVERLAP+ cards with it. Sorted by games played."""
    groups: list[dict] = []
    for ids, stats in sorted(decks.items(), key=lambda kv: -kv[1].games):
        for g in groups:
            if len(ids & g["main"]) >= ARCHETYPE_OVERLAP:
                break
        else:
            g = {"main": ids, "variants": []}
            groups.append(g)
        g["variants"].append((ids, stats))
    for g in groups:
        g["games"] = sum(s.games for _, s in g["variants"])
        g["wins"] = sum(s.wins for _, s in g["variants"])
        g["players"] = set().union(*(s.players for _, s in g["variants"]))
    groups.sort(key=lambda g: -g["games"])
    return groups


def smoothed_win_rate(wins: int, games: int) -> float:
    return (wins + WIN_RATE_PRIOR_GAMES / 2) / (games + WIN_RATE_PRIOR_GAMES)


def form_label(bits: int) -> str | None:
    if bits & cr.HERO_BIT:
        return "hero"
    if bits & cr.EVOLUTION_BIT:
        return "evo"
    return None


def deck_fit(layout: tuple[tuple[int, int], ...], owned: dict[int, dict], names: dict[int, str]) -> dict:
    """How ready a player is to play this exact layout: cards they don't have, special
    forms the deck uses that they haven't unlocked, and their levels."""
    missing, locked, levels = [], [], []
    for card_id, bits in layout:
        card = owned.get(card_id)
        name = names.get(card_id, str(card_id))
        if card is None:
            missing.append(name)
            continue
        if (lvl := cr.game_level(card)) is not None:
            levels.append((lvl, name))
        if bits and not card.get("evolutionLevel", 0) & bits:
            locked.append(f"{name} {form_label(bits)}")
    fit = {"missing_cards": missing, "locked_forms": locked}
    if levels:
        low = min(lvl for lvl, _ in levels)
        fit["avg_level"] = round(sum(lvl for lvl, _ in levels) / len(levels), 2)
        fit["lowest"] = [f"{name} {lvl}" for lvl, name in levels if lvl == low]
    fit["ready"] = not missing and not locked
    return fit


def fit_sort_key(fit: dict) -> tuple:
    return (len(fit["missing_cards"]), len(fit["locked_forms"]), -fit.get("avg_level", 0))


def describe(snapshot: Snapshot, owned_cards: list[dict], catalog: list[dict], *,
             top: int = 10, variants: int = 3, sort_by: str = "popularity",
             ready_only: bool = False, min_games: int = 30) -> dict:
    """Model-facing summary: archetypes with their most played variants, each variant's
    fit with the player's collection, and the most used cards."""
    names = {c["id"]: c["name"] for c in catalog}
    owned = {c["id"]: c for c in owned_cards}
    appearances = sum(s.games for s in snapshot.decks.values())

    out_groups = []
    for g in archetypes(snapshot.decks):
        shown = []
        for ids, stats in g["variants"][:variants]:
            layout = stats.layout()
            shown.append({
                "cards": [f"{names.get(i, i)} ({f})" if (f := form_label(b)) else names.get(i, str(i))
                          for i, b in layout],
                "games": stats.games,
                "win_rate": round(stats.wins / stats.games, 3),
                "link": cr.deck_link([i for i, _ in layout]),
                "your_fit": deck_fit(layout, owned, names),
            })
        best_fit = min((v["your_fit"] for v in shown), key=fit_sort_key)
        out_groups.append({
            "games": g["games"],
            "usage": round(g["games"] / appearances, 4) if appearances else 0,
            "win_rate": round(g["wins"] / g["games"], 3),
            "players": len(g["players"]),
            "win_conditions": sorted(names[i] for i in g["main"] if names.get(i) in cr.WIN_CONDITIONS),
            "variant_count": len(g["variants"]),
            "variants": shown,
            "_best_fit": best_fit,
            "_score": smoothed_win_rate(g["wins"], g["games"]),
        })

    out_groups = [g for g in out_groups if g["games"] >= min_games]
    if ready_only:
        out_groups = [g for g in out_groups if g["_best_fit"]["ready"]]
    if sort_by == "win_rate":
        out_groups.sort(key=lambda g: -g["_score"])
    elif sort_by == "fit":
        out_groups.sort(key=lambda g: (fit_sort_key(g["_best_fit"]), -g["games"]))
    elif sort_by != "popularity":
        raise ValueError("sort_by must be 'popularity', 'win_rate' or 'fit'")
    for rank, g in enumerate(out_groups, 1):
        g["rank"] = rank
        del g["_best_fit"], g["_score"]

    usage: Counter = Counter()
    wins: Counter = Counter()
    for ids, stats in snapshot.decks.items():
        for i in ids:
            usage[i] += stats.games
            wins[i] += stats.wins
    top_cards = [
        {"name": names.get(i, str(i)), "usage": round(n / appearances, 3), "win_rate": round(wins[i] / n, 3),
         "you_have": i in owned}
        for i, n in usage.most_common(15)
    ]

    return {
        "source": (f"Path of Legend battles from the battle logs of the top {snapshot.players_sampled} "
                   f"players, {_date(snapshot.first)} to {_date(snapshot.last)}"),
        "battles": snapshot.battles,
        "decks_seen": appearances,
        "archetypes": out_groups[:top],
        "top_cards": top_cards,
        "notes": ("usage = share of decks seen in that archetype. Win rates are against other "
                  "top players, so most sit near 50%; treat small samples (games) with care. "
                  "Variants of an archetype share at least 6 cards. Card labels show the form "
                  "played in that slot; locked_forms are forms the player hasn't unlocked. "
                  "ready means the player has every card and form; levels are separate."),
    }


def _date(battle_time: str | None) -> str:
    if not battle_time:
        return "?"
    return f"{battle_time[:4]}-{battle_time[4:6]}-{battle_time[6:8]}"
