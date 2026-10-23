# Clash Royale MCP

An [MCP](https://modelcontextprotocol.io) server that gives Claude, ChatGPT or any MCP client
access to your Clash Royale account: your card collection, current deck and battle log, plus
deck analysis. You can ask things like *"suggest a Hog Rider deck that fits my card levels"* or
*"why did I lose my last three games?"*

Data comes from the official [Clash Royale API](https://developer.clashroyale.com), called
through the [RoyaleAPI proxy](https://docs.royaleapi.com/proxy.html). Everything is read-only.
Decks can't be set in the game from outside, so instead the server builds a copy link that
opens the deck in the game.

## Tools

| Tool | What it returns |
|---|---|
| `get_player` | Profile summary: trophies, King Tower, arena, clan, record, and the current deck in slot order |
| `get_collection` | Every owned card with in-game level, Evolution/Hero status, star level and copies. Filters: `rarity`, `min_level` |
| `get_missing_cards` | Cards in the game that the player hasn't unlocked yet |
| `get_battle_log` | Recent battles: mode, result, crowns, trophy change, and both decks with the forms played |
| `get_card_catalog` | Every card in the game with rarity, elixir cost and type |
| `analyze_deck` | For 8 card names: average elixir, 4-card cycle cost, card types, win conditions, levels, cards not owned, and an in-game copy link |

All tools default to your own tag (`CLASHROYALE_PLAYER_TAG`), and each one also accepts a
`tag` argument to look up any other player. Card names in `analyze_deck` are forgiving:
`log` matches *The Log* and `pekka` matches *P.E.K.K.A*.

## Setup

### 1. Get an API key

1. Create an account at <https://developer.clashroyale.com> and go to **My Account → Create New Key**.
2. Under **Allowed IP Addresses**, enter the RoyaleAPI proxy IP: `45.79.218.79`. Check the
   current IP in the [proxy docs](https://docs.royaleapi.com/proxy.html) first.
   Because the key is tied to the proxy's IP rather than yours, it keeps working when your
   home IP changes and on any hosting provider.
3. Copy the token, which starts with `eyJ`.

### 2. Configure

Create a `.env` file in the project root. It's ignored by git and excluded from the Docker image.

```env
CLASHROYALE_API_KEY=eyJ...
CLASHROYALE_PLAYER_TAG=#YOURTAG
```

### 3. Install

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```powershell
uv sync
```

## Running

### Local (stdio): Claude Desktop and Claude Code

**Claude Desktop**: add the following to `%APPDATA%\Claude\claude_desktop_config.json`,
then restart the app:

```json
{
  "mcpServers": {
    "clash-royale": {
      "command": "uv",
      "args": ["--directory", "D:\\path\\to\\clash-royale-mcp", "run", "clash-royale-mcp"]
    }
  }
}
```

**Claude Code**:

```powershell
claude mcp add clash-royale -- uv --directory D:\path\to\clash-royale-mcp run clash-royale-mcp
```

The server loads `.env` from the project root, so the key never needs to go into a client config.

### Remote (HTTP): ChatGPT and claude.ai

ChatGPT and claude.ai connectors need an HTTPS URL. Run the server in HTTP mode:

```powershell
uv run clash-royale-mcp --http            # listens on 127.0.0.1:8000
```

Then expose it with a tunnel or deploy it (see [Docker](#docker)).

The server responds on `/` and `/mcp`, or only under `/<secret>` when `MCP_PATH_SECRET` is
set. It also serves `GET /healthz` for health checks. For a public server, turn on
[authentication](#authentication).

**ChatGPT**: turn on Developer mode under *Settings → Apps & Connectors → Advanced*, then
create a connector with the server URL. Choose *OAuth* if authentication is enabled, or
*No authentication* when using the secret path.

**claude.ai**: *Settings → Connectors → Add custom connector*, using the same URL.

**Tunnels**: if you're testing with ngrok or VS Code port forwarding, set the port to
**Public** and put the tunnel hostname in `MCP_ALLOWED_HOSTS`. Otherwise requests are
rejected with `421 Misdirected Request`.

## Configuration

| Variable | Required | Description |
|---|---|---|
| `CLASHROYALE_API_KEY` | yes | Clash Royale API token |
| `CLASHROYALE_PLAYER_TAG` | no | Default player tag, e.g. `#ABC123`. Without it, every call needs a `tag` argument |
| `CLASHROYALE_API_BASE` | no | API base URL. Default `https://proxy.royaleapi.dev/v1`. Use `https://api.clashroyale.com/v1` if your key is tied to your own IP |
| `GITHUB_CLIENT_ID` | no (HTTP) | Turns on [OAuth](#authentication). Requires the four variables below |
| `GITHUB_CLIENT_SECRET` | with OAuth | Secret of the GitHub OAuth app |
| `MCP_BASE_URL` | with OAuth | Public URL of the server without a path, e.g. `https://my-app.run.app`. Used as the OAuth issuer |
| `MCP_AUTH_SECRET` | with OAuth | Key used to sign client registrations, codes and tokens (32+ characters). Changing it logs everyone out |
| `MCP_ALLOWED_GITHUB_USERS` | with OAuth | Comma-separated GitHub usernames allowed to sign in (case-insensitive) |
| `MCP_API_KEYS` | no (HTTP) | Static [API keys](#api-keys) for scripts and clients that can send headers: `name=key,name=key` (names optional, keys 32+ characters). Accepted alongside OAuth, or used on their own |
| `MCP_PATH_SECRET` | no (HTTP) | Lightweight alternative to OAuth: MCP is served only at `/<secret>` and `/<secret>/mcp`, and every other path returns 404. Can't be combined with OAuth |
| `MCP_ALLOWED_HOSTS` | no (HTTP) | Comma-separated public hostnames to accept, or `*` to turn the host check off (fine for a deployed public server) |
| `HOST` / `PORT` | no (HTTP) | Bind address and port. Default `127.0.0.1:8000`. Also settable with `--host` / `--port` |

## Authentication

The HTTP transport implements the [MCP authorization spec](https://modelcontextprotocol.io/specification/latest/basic/authorization)
(OAuth 2.1). ChatGPT, claude.ai and other MCP clients find and use it automatically:

1. A request without a token gets `401` with a `WWW-Authenticate` header pointing to
   `/.well-known/oauth-protected-resource/mcp`, which points to the authorization server
   metadata at `/.well-known/oauth-authorization-server`.
2. The client registers itself (`POST /register`, dynamic client registration) and starts an
   authorization code flow with PKCE (`/authorize`).
3. The server sends the user to **GitHub** to sign in. GitHub redirects back to
   `/auth/github/callback`, where the server checks the username against
   `MCP_ALLOWED_GITHUB_USERS` and sends the user back to the client with an authorization code.
4. The client exchanges the code at `/token` for an access token (1 h) and a refresh token
   (30 days, replaced each time it's used).

**Stateless by design.** Client registrations, authorization codes and tokens are JWTs signed
with `MCP_AUTH_SECRET`. A `client_id` contains the client's registered metadata, and its secret
is derived from it with HMAC. Nothing is stored, so the server survives restarts and works on
scale-to-zero hosting (Cloud Run) without a database. As a result:

- **Removing a user** from `MCP_ALLOWED_GITHUB_USERS` cuts them off on their next request,
  because the list is checked whenever a token is used or refreshed.
- **Changing `MCP_AUTH_SECRET`** invalidates every registration and token at once.
- **Individual tokens can't be revoked**, and single use of codes and refresh tokens is enforced
  per instance. Short code (5 min) and access token (1 h) lifetimes limit the risk.

### Setting it up

1. Create a GitHub OAuth app at <https://github.com/settings/developers> → **New OAuth App**:
   - **Homepage URL:** your `MCP_BASE_URL`
   - **Authorization callback URL:** `<MCP_BASE_URL>/auth/github/callback`
2. Copy its client ID, and generate a client secret.
3. Generate a signing key: `python -c "import secrets; print(secrets.token_urlsafe(48))"`
4. Set the variables:

   ```env
   MCP_BASE_URL=https://my-app.run.app
   MCP_AUTH_SECRET=<signing key>
   GITHUB_CLIENT_ID=<client id>
   GITHUB_CLIENT_SECRET=<client secret>
   MCP_ALLOWED_GITHUB_USERS=your-github-username
   ```

5. In ChatGPT or claude.ai, add the connector with URL `<MCP_BASE_URL>/mcp` and choose OAuth.
   The client registers itself, so you don't need to enter a client ID.

For local testing, use `MCP_BASE_URL=http://localhost:8000` and a second OAuth app with that
callback URL. GitHub allows only one callback URL per app.

### API keys

For scripts, smoke tests, CI and clients that can send headers (Claude Code, MCP Inspector),
static keys skip the browser login:

```env
MCP_API_KEYS=laptop=<key>,ci=<another key>
```

Generate keys the same way as the signing key. Each name identifies its key, so you can remove
one without affecting the others. Keys work alongside OAuth, and when OAuth isn't configured,
they protect the server on their own. Send a key as a bearer token:

```powershell
# Claude Code
claude mcp add --transport http clash-royale https://my-app.run.app/mcp --header "Authorization: Bearer <key>"
```

```bash
# Smoke test
curl -X POST https://my-app.run.app/mcp \
  -H "Authorization: Bearer <key>" -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

ChatGPT and claude.ai connectors can't send custom headers, so they always use OAuth.

### Without OAuth

For quick tests, `MCP_PATH_SECRET` is a lightweight alternative: the URL itself acts as the
credential. Generate the secret the same way as the signing key above.

## Security

The server only reads data, and that data is public anyway: anyone who knows a player tag can
see the same profile on RoyaleAPI. The API key stays on the server and is never returned to
clients. Without auth, the realistic risk from an exposed URL is someone using up your API quota.

- **Public deployments** should use OAuth, or at least `MCP_PATH_SECRET`.
- **Tunnels:** keep the port private when you're not using it.
- **Secrets** (`CLASHROYALE_API_KEY`, `GITHUB_CLIENT_SECRET`, `MCP_AUTH_SECRET`) belong in the
  hosting platform's secret store, not in plain environment variables or the image.

## Docker

```powershell
docker build -t clash-royale-mcp .
docker run --env-file .env -e MCP_ALLOWED_HOSTS=* -p 8000:8000 clash-royale-mcp
```

The image runs HTTP mode on `0.0.0.0:$PORT`, so it works with platforms that set `PORT`,
such as Google Cloud Run. On a hosted platform, keep `CLASHROYALE_API_KEY` in the platform's
secret store instead of a plain environment variable.

## Clash Royale API quirks

The API isn't fully documented, and several fields don't mean what their names suggest.
Everything below was checked against live responses. The server handles all of it, so tool
output is already corrected.

### Card levels are per rarity

`level` and `maxLevel` use a different scale for each rarity: commons max out at 16, rares at
14, epics at 11, legendaries at 8 and champions at 6. The in-game level is:

```
game_level = level + (16 - maxLevel)
```

For example, an epic with `level: 10, maxLevel: 11` is level 15 in the game. Tower troops
(`supportCards`) use the same scale.

### Evolutions and Heroes are bit flags

Both use the same two fields, and despite their names, the fields hold bit flags rather than
levels:

| Field | Meaning |
|---|---|
| `maxEvolutionLevel` | Which special forms the card **has**: `1` = Evolution, `2` = Hero, `3` = both |
| `evolutionLevel` | Which of those forms the player has **unlocked**, using the same bits |

So a Valkyrie with `evolutionLevel: 1, maxEvolutionLevel: 3` has its Evolution unlocked and
its Hero locked, not "level 1 of 3". The server outputs this as
`"evolution": "unlocked", "hero": "locked"`, and only includes the forms the card actually has.

Evidence: across every card in the catalog and in a real collection, `maxEvolutionLevel`
matches exactly which artwork the card has (`evolutionMedium` / `heroMedium` icons), and no
card ever has an unlocked bit that its maximum lacks. The
[cr-deck-builder](https://github.com/samaksh-bajaj/cr-deck-builder) project found the same
thing independently across 3,670 card records
([API_NOTES.md](https://github.com/samaksh-bajaj/cr-deck-builder/blob/main/API_NOTES.md)).

Notes:
- **Champions** (rarity `champion`, e.g. Archer Queen) are separate cards, not Hero forms,
  and always have `maxEvolutionLevel: 0`.
- In the profile, these fields show **what the player owns, not what's equipped**. In the
  **battle log**, they reflect the form actually played in that match: a card with an
  unlocked Evolution shows no Evolution if it wasn't in an Evolution slot. `get_battle_log`
  shows this, as in `Valkyrie (14, evo)`.

### `currentDeck` can be missing the champion

`GET /players/{tag}` sometimes returns only **7 cards** in `currentDeck`. The battle log for the
same deck shows all 8, and the missing card is the champion.

Deck order follows the in-game slots: **slot 1** is the Evolution slot, **slot 2** the
Champion/Hero slot, and **slot 3** takes either. What we've seen:

- Here, slot 2 held a **Hero** (Ice Wizard) and slot 3 held a **Champion** (Archer Queen).
  The Hero was returned and the Champion was left out.
- cr-deck-builder found 77 of the top 300 players' decks with 7 cards, none of which contained
  a champion, and every champion in the complete decks was in slot 2. Their theory is that the
  API drops a Hero in the champion slot. Our example points to the API dropping a champion
  that **isn't in slot 2**. Both theories fit "a hero/champion slot combination the API can't
  represent". There's no official statement from Supercell.

**How the server handles it:** when `currentDeck` has fewer than 8 cards, `get_player` looks
for the most recent battle whose deck contains **all** the profile's cards. It then rebuilds
the deck in that battle's slot order and marks the recovered card:

```json
{ "name": "Archer Queen", "rarity": "champion", "level": 15, "source": "battle log (20261023T100220.000Z)" }
```

A `deck_note` field explains that the card was inferred. If no recent battle matches (for
example, you changed the deck and haven't played with it yet), the server returns the 7 cards
with a note saying the champion couldn't be recovered. Other projects simply discard these
decks.

### Other notes

- Tags are normalized: case and the `#` don't matter, and the letter `O` is treated as the digit `0`.
- Some cards have no `elixirCost` (e.g. Mirror); deck averages skip them.
- Responses are cached for 60 s (player and battle log) and 24 h (card catalog).
- `expLevel` comes from the retired XP system and no longer matches anything in the game.

## Project layout

```
src/clash_royale_mcp/
  client.py   # async Clash Royale API client: caching, tag normalization, errors
  cards.py    # level conversion, Evolution/Hero flags, deck analysis, copy links
  auth.py     # stateless OAuth 2.1 authorization server with GitHub login
  server.py   # MCP tools, champion recovery, stdio/HTTP entry point
tests/
  test_auth.py   # end-to-end OAuth flow, replay, PKCE, allow-list, tampering, API keys
  test_cards.py  # level and form decoding, card lookup, deck analysis
Dockerfile
```

Run the tests with:

```powershell
uv run pytest
```
