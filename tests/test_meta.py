from clash_royale_mcp import meta

# Card ids 1..12; decks A and A2 share 7 cards (same archetype), B shares only 4 with A.
DECK_A = list(range(1, 9))
DECK_A2 = [1, 2, 3, 4, 5, 6, 7, 9]
DECK_B = [1, 2, 3, 4, 9, 10, 11, 12]
CATALOG = [{"id": i, "name": f"Card{i}"} for i in range(1, 13)]
CATALOG[1]["name"] = "Hog Rider"  # id 2, a win condition


def player(tag, deck, crowns, evo_slot1=False):
    cards = [{"id": i, "name": f"Card{i}"} for i in deck]
    if evo_slot1:
        cards[0]["evolutionLevel"] = 1
    return {"tag": tag, "crowns": crowns, "cards": cards}


def battle(time, me, opp, kind="pathOfLegend"):
    return {"type": kind, "battleTime": time, "team": [me], "opponent": [opp]}


def test_collect_dedupes_battles_seen_from_both_sides():
    b = battle("20261210T100000.000Z", player("#P1", DECK_A, 3), player("#P2", DECK_B, 1))
    mirrored = battle("20261210T100000.000Z", player("#P2", DECK_B, 1), player("#P1", DECK_A, 3))
    other = battle("20261210T110000.000Z", player("#P1", DECK_A, 0), player("#P3", DECK_A2, 1))
    ladder = battle("20261210T120000.000Z", player("#P1", DECK_A, 1), player("#P4", DECK_B, 0), kind="PvP")
    old = battle("20261101T000000.000Z", player("#P1", DECK_A, 1), player("#P5", DECK_B, 0))

    snap = meta.collect([[b, other, ladder, old], [mirrored]], since="20261201T000000.000Z")

    assert snap.battles == 2
    a = snap.decks[frozenset(DECK_A)]
    assert (a.games, a.wins, a.players) == (2, 1, {"#P1"})
    assert snap.decks[frozenset(DECK_B)].games == 1
    assert snap.first == "20261210T100000.000Z"


def test_archetypes_group_decks_sharing_six_cards():
    logs = [[
        battle(f"2026121{i}T000000.000Z", player("#P1", DECK_A, 1), player("#P2", DECK_A2, 0))
        for i in range(3)
    ] + [battle("20261215T000000.000Z", player("#P1", DECK_A, 1), player("#P3", DECK_B, 0))]]
    groups = meta.archetypes(meta.collect(logs).decks)
    assert len(groups) == 2
    assert groups[0]["games"] == 7 and groups[0]["main"] == frozenset(DECK_A)
    assert len(groups[0]["variants"]) == 2


def test_deck_fit_reports_missing_cards_locked_forms_and_levels():
    owned = {
        1: {"id": 1, "level": 14, "maxLevel": 14, "evolutionLevel": 0},  # evo not unlocked
        2: {"id": 2, "level": 12, "maxLevel": 14},
    }
    names = {c["id"]: c["name"] for c in CATALOG}
    fit = meta.deck_fit(((1, 1), (2, 0), (3, 0)), owned, names)
    assert fit["missing_cards"] == ["Card3"]
    assert fit["locked_forms"] == ["Card1 evo"]
    assert fit["avg_level"] == 15.0
    assert fit["lowest"] == ["Hog Rider 14"]
    assert fit["ready"] is False


def test_describe_sorts_and_filters():
    logs = [[
        battle(f"202612{10 + i}T000000.000Z", player("#P1", DECK_A, 1, evo_slot1=True), player("#P2", DECK_B, 0))
        for i in range(5)
    ]]
    snap = meta.collect(logs)
    owned = [{"id": i, "level": 14, "maxLevel": 14} for i in DECK_B]

    result = meta.describe(snap, owned, CATALOG, min_games=1)
    first = result["archetypes"][0]
    assert first["win_rate"] == 1.0 and first["win_conditions"] == ["Hog Rider"]
    assert first["variants"][0]["cards"][0] == "Card1 (evo)"
    assert result["top_cards"][0]["usage"] == 1.0  # cards 1-4 are in every deck

    by_fit = meta.describe(snap, owned, CATALOG, sort_by="fit", min_games=1)
    assert by_fit["archetypes"][0]["variants"][0]["your_fit"]["ready"] is True

    ready = meta.describe(snap, owned, CATALOG, ready_only=True, min_games=1)
    assert len(ready["archetypes"]) == 1

    assert meta.describe(snap, owned, CATALOG)["archetypes"] == []  # below default min_games
