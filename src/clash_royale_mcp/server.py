"""MCP server exposing a Clash Royale player's collection, deck and battles."""

import argparse
import logging
import os
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import PlainTextResponse

from . import cards as cr
from .auth import CALLBACK_PATH, AuthConfig, GitHubOAuthProvider, api_keys_from_env, match_api_key
from .client import client_from_env

# Load .env from the project root so it works no matter which cwd the MCP host uses.
load_dotenv(Path(__file__).resolve().parents[2] / ".env")
logging.getLogger("httpx").setLevel(logging.WARNING)

# OAuth only applies to the HTTP transport; it's enabled by setting GITHUB_CLIENT_ID.
auth_config = AuthConfig.from_env()
api_keys = api_keys_from_env()
auth_provider = GitHubOAuthProvider(auth_config, api_keys) if auth_config else None

mcp = MCPServer(
    "clash-royale",
    instructions=(
        "Clash Royale data for the user's account. Card levels are already converted to "
        "in-game levels (max 16). A card's 'evolution' / 'hero' field is present only if that "
        "form exists for the card, and says whether the user has it unlocked; Champions "
        "(rarity 'champion') are separate cards, not hero forms. Use get_collection before "
        "suggesting decks so suggestions "
        "fit the user's card levels, and analyze_deck to check a deck and get its copy link."
    ),
    auth_server_provider=auth_provider,
    auth=auth_config.settings() if auth_config else None,
)
if auth_provider:
    mcp.custom_route(CALLBACK_PATH, methods=["GET"])(auth_provider.github_callback)
_client = client_from_env()


def _tag(tag: str | None) -> str:
    tag = tag or os.environ.get("CLASHROYALE_PLAYER_TAG")
    if not tag:
        raise ValueError("No player tag given and CLASHROYALE_PLAYER_TAG is not set")
    return tag


@mcp.tool()
async def get_player(tag: str | None = None) -> dict:
    """Profile summary: trophies, king tower, arena, clan, record and current deck.
    Defaults to the user's own tag."""
    p = await _client.player(_tag(tag))
    deck = [cr.summarize_card(c) for c in p.get("currentDeck", [])]
    deck_note = None
    if len(deck) < 8:
        # The profile omits the champion slot. Recover it from the most recent battle
        # whose deck contains all the profile's cards, and flag it as inferred.
        current_ids = {c["id"] for c in deck}
        owned = {c["id"]: c for c in p.get("cards", [])}
        for b in await _client.battle_log(p["tag"]):
            used = b["team"][0].get("cards", [])
            if len(used) == 8 and current_ids <= {c["id"] for c in used}:
                # Battle decks keep the in-game slot order, which matters (slot 1 is the
                # evolution slot, 2 the champion/hero slot), so rebuild the deck in it.
                by_id = {c["id"]: c for c in deck}
                deck = []
                for c in used:
                    card = by_id.get(c["id"])
                    if card is None:
                        card = cr.summarize_card(owned.get(c["id"], c))
                        card["source"] = f"battle log ({b.get('battleTime')})"
                    deck.append(card)
                deck_note = (
                    "The API omits the champion slot from the profile deck; cards marked "
                    "with 'source' were taken from the latest battle using this deck and "
                    "may be out of date if the deck changed since."
                )
                break
        else:
            deck_note = (
                f"The API returned only {len(deck)} cards (the champion slot is not "
                "reported) and no recent battle used this deck to recover it."
            )
    return {
        "tag": p["tag"],
        "name": p["name"],
        "trophies": p.get("trophies"),
        "best_trophies": p.get("bestTrophies"),
        "king_tower_level": p.get("kingTowerLevel"),
        "arena": p.get("arena", {}).get("name"),
        "clan": p.get("clan", {}).get("name"),
        "wins": p.get("wins"),
        "losses": p.get("losses"),
        "three_crown_wins": p.get("threeCrownWins"),
        "current_streak": p.get("currentWinLoseStreak"),
        "path_of_legend": p.get("currentPathOfLegendSeasonResult"),
        "current_deck": deck,
        **({"deck_note": deck_note} if deck_note else {}),
        "tower_troop": [cr.summarize_card(c) for c in p.get("currentDeckSupportCards", [])],
    }


@mcp.tool()
async def get_collection(
    tag: str | None = None,
    rarity: str | None = None,
    min_level: int | None = None,
) -> dict:
    """All cards the player owns with in-game level, evolution, star level and copies,
    sorted by level. Optionally filter by rarity (common/rare/epic/legendary/champion)
    or minimum level. Also lists tower troops."""
    p = await _client.player(_tag(tag))
    owned = [cr.summarize_card(c) for c in p.get("cards", [])]
    if rarity:
        owned = [c for c in owned if c["rarity"] == rarity.lower()]
    if min_level is not None:
        owned = [c for c in owned if c.get("level", 0) >= min_level]
    owned.sort(key=lambda c: (-c.get("level", 0), c["name"]))
    return {
        "king_tower_level": p.get("kingTowerLevel"),
        "card_count": len(owned),
        "cards": owned,
        "tower_troops": [cr.summarize_card(c) for c in p.get("supportCards", [])],
    }


@mcp.tool()
async def get_missing_cards(tag: str | None = None) -> list[dict]:
    """Cards in the game that the player has not unlocked yet."""
    p = await _client.player(_tag(tag))
    owned_ids = {c["id"] for c in p.get("cards", [])}
    catalog = (await _client.cards())["items"]
    return [
        {"name": c["name"], "rarity": c.get("rarity"), "elixir": c.get("elixirCost")}
        for c in catalog
        if c["id"] not in owned_ids
    ]


@mcp.tool()
async def get_battle_log(tag: str | None = None, limit: int = 10) -> list[dict]:
    """Recent battles (newest first): mode, result, crowns, and both decks with levels."""
    battles = await _client.battle_log(_tag(tag))
    out = []
    for b in battles[:limit]:
        me, opp = b["team"][0], b["opponent"][0]
        crowns, opp_crowns = me.get("crowns", 0), opp.get("crowns", 0)
        out.append({
            "time": b.get("battleTime"),
            "type": b.get("type"),
            "mode": b.get("gameMode", {}).get("name"),
            "result": "win" if crowns > opp_crowns else "loss" if crowns < opp_crowns else "draw",
            "score": f"{crowns}-{opp_crowns}",
            "trophy_change": me.get("trophyChange"),
            "my_deck": [cr.short_label(c) for c in me.get("cards", [])],
            "opponent": opp.get("name"),
            "opponent_trophies": opp.get("startingTrophies"),
            "opponent_deck": [cr.short_label(c) for c in opp.get("cards", [])],
        })
    return out


@mcp.tool()
async def get_card_catalog() -> list[dict]:
    """Every card in the game with rarity, elixir cost and max evolution level."""
    catalog = (await _client.cards())["items"]
    return [
        {
            "name": c["name"],
            "id": c["id"],
            "rarity": c.get("rarity"),
            "elixir": c.get("elixirCost"),
            "type": cr.card_type(c),
            "max_evolution": c.get("maxEvolutionLevel", 0),
        }
        for c in catalog
    ]


@mcp.tool()
async def analyze_deck(card_names: list[str], tag: str | None = None) -> dict:
    """Check a deck of 8 card names against the player's collection: average elixir,
    4-card cycle cost, card types, win conditions, levels, cards not owned, and an
    in-game copy link."""
    p = await _client.player(_tag(tag))
    catalog = (await _client.cards())["items"]
    return cr.analyze_deck(card_names, p.get("cards", []), catalog)


def main() -> None:
    parser = argparse.ArgumentParser(description="Clash Royale MCP server")
    parser.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
    # Hosting platforms pass HOST/PORT through the environment.
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    args = parser.parse_args()

    if not args.http:
        mcp.run()
        return
    uvicorn.run(build_http_app(args.host), host=args.host, port=args.port)


def _has_api_key(scope) -> bool:
    header = dict(scope["headers"]).get(b"authorization", b"").decode("latin-1")
    scheme, _, token = header.partition(" ")
    return scheme.lower() == "bearer" and match_api_key(token.strip(), api_keys) is not None


def build_http_app(host: str = "127.0.0.1"):
    """ASGI app for the streamable HTTP transport, with OAuth or the secret path applied."""
    secret = os.environ.get("MCP_PATH_SECRET", "").strip("/")
    if auth_config and secret:
        raise RuntimeError("Use either OAuth (GITHUB_CLIENT_ID) or MCP_PATH_SECRET, not both")

    # Public hostnames (e.g. a tunnel or deploy domain) must be allowed explicitly, otherwise
    # DNS-rebinding protection rejects requests whose Host header isn't localhost.
    # "*" turns the check off, which is fine for a server that is meant to be public.
    extra = [h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    if auth_config and extra != ["*"]:
        extra.append(urlparse(auth_config.base_url).netloc)
    if extra == ["*"]:
        security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    else:
        security = TransportSecuritySettings(
            allowed_hosts=["localhost:*", "127.0.0.1:*", *extra, *(f"{h}:*" for h in extra)],
            allowed_origins=["https://chatgpt.com", "https://claude.ai", *(f"https://{h}" for h in extra)],
        )
    app = mcp.streamable_http_app(stateless_http=True, transport_security=security, host=host)

    # With MCP_PATH_SECRET set, MCP is only served under /<secret> (and /<secret>/mcp);
    # every other path is a 404, so the URL itself acts as the credential. With OAuth, the
    # SDK's auth routes (/authorize, /token, /.well-known/...) must stay reachable.
    prefix = f"/{secret}" if secret else ""
    mcp_paths = {prefix or "/", f"{prefix}/", f"{prefix}/mcp"}
    not_found = PlainTextResponse("Not Found", status_code=404)
    unauthorized = PlainTextResponse("Unauthorized", status_code=401, headers={"WWW-Authenticate": "Bearer"})
    healthy = PlainTextResponse("ok")
    # With OAuth, API keys are checked by the provider; without it, they're checked here.
    check_keys = bool(api_keys) and not auth_config

    async def asgi(scope, receive, send):
        if scope["type"] == "http":
            path = scope["path"]
            if path == "/healthz":
                return await healthy(scope, receive, send)
            if path in mcp_paths:
                if check_keys and not _has_api_key(scope):
                    return await unauthorized(scope, receive, send)
                scope = {**scope, "path": "/mcp", "raw_path": b"/mcp"}
            elif not auth_config:
                return await not_found(scope, receive, send)
        await app(scope, receive, send)

    return asgi


if __name__ == "__main__":
    main()
