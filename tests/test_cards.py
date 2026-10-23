from clash_royale_mcp import cards as cr

VALKYRIE = {"name": "Valkyrie", "id": 26000011, "rarity": "rare", "elixirCost": 4,
            "level": 12, "maxLevel": 14, "evolutionLevel": 1, "maxEvolutionLevel": 3}
ICE_WIZARD = {"name": "Ice Wizard", "id": 26000023, "rarity": "legendary", "elixirCost": 3,
              "level": 6, "maxLevel": 8, "evolutionLevel": 2, "maxEvolutionLevel": 2}
ARCHER_QUEEN = {"name": "Archer Queen", "id": 26000072, "rarity": "champion", "elixirCost": 5,
                "level": 5, "maxLevel": 6}
THE_LOG = {"name": "The Log", "id": 28000011, "rarity": "legendary", "elixirCost": 2, "level": 5, "maxLevel": 8}
MIRROR = {"name": "Mirror", "id": 28000006, "rarity": "epic", "level": 4, "maxLevel": 11}


def test_game_level_normalizes_rarity_scales():
    assert cr.game_level(VALKYRIE) == 14
    assert cr.game_level(ICE_WIZARD) == 14
    assert cr.game_level(ARCHER_QUEEN) == 15
    assert cr.game_level({"name": "x", "id": 1}) is None


def test_special_forms_are_bit_flags():
    assert cr.special_forms(VALKYRIE) == {"evolution": "unlocked", "hero": "locked"}
    assert cr.special_forms(ICE_WIZARD) == {"hero": "unlocked"}
    assert cr.special_forms(ARCHER_QUEEN) == {}


def test_short_label_shows_forms():
    assert cr.short_label(VALKYRIE) == "Valkyrie (14, evo)"
    assert cr.short_label(ICE_WIZARD) == "Ice Wizard (14, hero)"


def test_find_card_is_forgiving():
    cards = [VALKYRIE, THE_LOG, {"name": "P.E.K.K.A", "id": 26000004}, {"name": "Electro Wizard", "id": 26000042}]
    assert cr.find_card("log", cards) is THE_LOG
    assert cr.find_card("pekka", cards)["name"] == "P.E.K.K.A"
    assert cr.find_card("electro wiz", cards)["name"] == "Electro Wizard"
    assert cr.find_card("wiz", [ICE_WIZARD, {"name": "Electro Wizard", "id": 2}]) is None  # ambiguous


def test_analyze_deck():
    owned = [VALKYRIE, ICE_WIZARD, ARCHER_QUEEN, THE_LOG, MIRROR]
    catalog = [*owned, {"name": "Hog Rider", "id": 26000021, "rarity": "rare", "elixirCost": 4}]
    result = cr.analyze_deck(["valkyrie", "ice wizard", "archer queen", "log", "mirror", "hog rider", "nope"],
                             owned, catalog)
    assert result["card_count"] == 6
    assert result["not_owned"] == ["Hog Rider"]
    assert result["unknown_cards"] == ["nope"]
    assert result["win_conditions"] == ["Hog Rider"]
    assert result["avg_elixir"] == 3.6  # Mirror has no cost and is skipped
    assert "warning" in result
    assert result["link"].startswith("https://link.clashroyale.com/deck/en?deck=26000011;")
