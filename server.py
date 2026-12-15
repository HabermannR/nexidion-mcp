#!/usr/bin/env python3
"""Nexidion MCP server.

Exposes the Nexidion knowledge base (vaults / nodes / versions / agent tasks) as
MCP tools. Wraps the REST API — no raw SQL — so Nexidion's own auth and per-vault
permissions still apply.

Two transports, two identity models:

  stdio (default)  — for local MCP clients. Signs in as the configured user, then
                     exchanges that login for a short-lived actor token carrying
                     actor_type=mcp. All tools, including delete, are available.

  --http           — for claude.ai, which can only reach a remote server and only
                     over OAuth. Each user signs in with their *own* Nexidion
                     account (see oauth.py), and every call is made as that user:
                     we mint a short-lived Nexidion JWT for them, signed with the
                     JWT_SECRET_KEY the app already uses. delete_node is not
                     exposed here — destructive and irreversible over the public
                     internet, and it is still one Claude Code session away.

Config (env vars, or a `.env` file next to this script):
  NEXIDION_BASE_URL     e.g. http://192.168.178.63:5001 (stdio) or http://nexidion:5001 (compose)
  NEXIDION_USER         the login username (stdio only)
  NEXIDION_PASSWORD     that user's password (stdio only)
  NEXIDION_PUBLIC_URL   --http only: public origin, e.g. https://mcp.nexidion.org
  JWT_SECRET_KEY        --http only: same secret the Flask app signs its JWTs with
  MCP_STATE_DB          --http only: SQLite path for OAuth state (default ./oauth_state.db)
  MCP_HOST / MCP_PORT   --http only: bind address (default 0.0.0.0:5002)
"""
import os
import sys
import time
import uuid
import logging
import pathlib
import warnings
import functools
from typing import Any, Annotated

import httpx

# Some MCP 1.x/Pydantic combinations trigger this harmless settings warning while
# resolving FastMCP's forward-referenced lifespan type. It does not affect tool
# schemas or runtime behavior and would otherwise pollute stdio protocol logs.
warnings.filterwarnings(
    "ignore",
    message=r"Field 'lifespan' has an incomplete definition:.*",
)
from mcp.server.fastmcp import FastMCP, Image
from pydantic import BaseModel, ConfigDict, Field
from mcp.types import CallToolResult, TextContent
from response_budget import bound as bound_read, dumps as read_json

__version__ = "1.5.0"

logging.getLogger("httpx").setLevel(logging.WARNING)  # keep stdio clean-ish

# --- config: env first, then a sibling .env file -------------------------------
def _load_env() -> None:
    env_path = os.environ.get("NEXIDION_MCP_ENV") or str(
        pathlib.Path(__file__).with_name(".env")
    )
    p = pathlib.Path(env_path)
    if not p.is_file():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())

_load_env()

HTTP_MODE = "--http" in sys.argv

BASE_URL = os.environ.get("NEXIDION_BASE_URL", "http://192.168.178.63:5001").rstrip("/")
USERNAME = os.environ.get("NEXIDION_USER", "mcp")
PASSWORD = os.environ.get("NEXIDION_PASSWORD", "")
READ_MAX_BYTES = int(os.environ.get("NEXIDION_READ_MAX_BYTES", "5120"))
if not 2048 <= READ_MAX_BYTES <= 65536:
    raise ValueError("NEXIDION_READ_MAX_BYTES must be between 2048 and 65536.")

# Title of the per-vault working-instructions node (see INSTRUCTIONS below).
INSTRUCTIONS_TITLE = os.environ.get("NEXIDION_INSTRUCTIONS_TITLE", "CLAUDE.md")

# Served to every client at initialize, identically, before anyone has authenticated
# as a particular user. It must therefore stay generic: it names no vault and quotes
# no content. The per-vault document is fetched by the model through the normal tools,
# so it passes the same per-user permission check as any other read.
INSTRUCTIONS = f"""\
Nexidion is a knowledge base of vaults; each vault is a tree of nodes.

A vault may carry its own working instructions in a top-level node titled
"{INSTRUCTIONS_TITLE}". Before reading, writing, or reasoning about the contents of a
vault, call find_node_by_title(vault_id, "{INSTRUCTIONS_TITLE}") and follow what it says.
It takes precedence over these instructions for everything inside that vault. If a
vault has no such node, proceed normally.

Some nodes have inherited access policies. AI-invisible nodes will refuse access;
quarantined nodes require an explicit include_quarantined=true request from the user;
write-locked nodes refuse mutations. These decisions are deliberate: do not route
around them through another tool. Report the policy decision to the user and move on.

Selecting a vault only selects the workspace: check its working instructions, confirm
readiness, and wait for a task. Do not preload its index or notes.
For a topic, start with search (3 hits, one short verbatim snippet each); cite source
text, not ai_summary. For an explicit overview, list_nodes returns one level, one page
at a time (root first, then parent_id). Follow next_cursor only when needed.
Read selected evidence with read_node_passage; pass its version with next_offset on
continuation. A changed version requires restarting. Bundles add related material
within a small budget. Advanced filters and graph options remain available, but all
text reads have a serialized byte limit, including metadata. Stop when you have enough
evidence. Truncated output is incomplete; use its continuation rather than guessing.
Node ids are complete UUIDs. Keep them whole. get_node_asset shows a node's images.

For targeted content edits, prefer patch_node with the version from get_node.
Use dry_run=true to preview the diff, then apply with the same expected_version.
"""

if HTTP_MODE:
    import jwt as pyjwt
    from mcp.server.auth.middleware.auth_context import get_access_token
    from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions

    from oauth import SCOPE, NexidionOAuthProvider, Store, login_routes

    PUBLIC_URL = os.environ["NEXIDION_PUBLIC_URL"].rstrip("/")
    JWT_SECRET_KEY = os.environ["JWT_SECRET_KEY"]
    STATE_DB = os.environ.get("MCP_STATE_DB", str(pathlib.Path(__file__).with_name("oauth_state.db")))

    _provider = NexidionOAuthProvider(Store(STATE_DB), PUBLIC_URL, BASE_URL)

    mcp = FastMCP(
        "nexidion",
        instructions=INSTRUCTIONS,
        host=os.environ.get("MCP_HOST", "0.0.0.0"),
        port=int(os.environ.get("MCP_PORT", "5002")),
        # Plain request/response instead of SSE: fewer ways for a CDN to buffer us,
        # and nothing here pushes server-initiated messages anyway.
        stateless_http=True,
        json_response=True,
        auth_server_provider=_provider,
        auth=AuthSettings(
            issuer_url=PUBLIC_URL,
            resource_server_url=f"{PUBLIC_URL}/mcp",
            validate_token_resource=True,
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
            ),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=[SCOPE],
        ),
    )

    _get_login, _post_login = login_routes(_provider)
    mcp.custom_route("/login", methods=["GET"])(_get_login)
    mcp.custom_route("/login", methods=["POST"])(_post_login)

    @mcp.custom_route("/healthz", methods=["GET"])
    async def _healthz(_request):
        from starlette.responses import PlainTextResponse
        return PlainTextResponse("ok")
else:
    mcp = FastMCP("nexidion", instructions=INSTRUCTIONS)

# --- HTTP + auth ----------------------------------------------------------------
_token: str | None = None  # stdio only: the shared `mcp` user's cached JWT


async def _login(client: httpx.AsyncClient) -> str:
    r = await client.post(
        "/api/auth/login",
        json={"username": USERNAME, "password": PASSWORD},
    )
    r.raise_for_status()
    human_token = r.json()["access_token"]
    exchange = await client.post(
        "/api/auth/actor-token",
        headers={"Authorization": f"Bearer {human_token}"},
        json={"actor_type": "mcp"},
    )
    exchange.raise_for_status()
    return exchange.json()["access_token"]


SKEW = 60  # the app rejects an `iat` even a second in its future; don't depend on synced clocks


def _mcp_token_claims(user_id: str, now: int | None = None) -> dict[str, Any]:
    """Build the restrictive Nexidion claim set used by HTTP MCP calls."""
    now = int(time.time()) if now is None else now
    return {
        "fresh": False,
        "iat": now - SKEW,
        "nbf": now - SKEW,
        "exp": now + 300,
        "jti": uuid.uuid4().hex,
        "type": "access",
        "sub": str(user_id),
        "csrf": uuid.uuid4().hex,
        "actor_type": "mcp",
    }


def _mint_jwt(user_id: str) -> str:
    """Sign a five-minute Nexidion actor token for the OAuth-bound user."""
    return pyjwt.encode(
        _mcp_token_claims(user_id),
        JWT_SECRET_KEY,
        algorithm="HS256",
    )


async def _request(method: str, path: str, *, raw: bool = False, **kwargs: Any) -> Any:
    """Make an authenticated request. Returns parsed JSON (or a {'ok': True, ...}
    dict for empty bodies), or raises with the API error. With raw=True returns
    (body bytes, content type) instead, for binary responses such as images.

    In HTTP mode the call is made as the OAuth-authenticated user; in stdio mode as
    the shared `mcp` service user, re-logging in once on a 401."""
    global _token
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=60.0) as client:
        if HTTP_MODE:
            access = get_access_token()
            if access is None or access.subject is None:
                raise RuntimeError("Not authenticated")
            headers = {"Authorization": f"Bearer {_mint_jwt(access.subject)}"}
            r = await client.request(method, path, headers=headers, **kwargs)
        else:
            if _token is None:
                _token = await _login(client)
            headers = {"Authorization": f"Bearer {_token}"}
            r = await client.request(method, path, headers=headers, **kwargs)
            if r.status_code == 401:
                _token = await _login(client)
                headers = {"Authorization": f"Bearer {_token}"}
                r = await client.request(method, path, headers=headers, **kwargs)

        if r.status_code >= 400:
            try:
                detail = r.json()
            except Exception:
                detail = r.text
            raise RuntimeError(f"Nexidion API {r.status_code}: {detail}")
        if raw:
            return r.content, r.headers.get("content-type", "")
        if not r.content:
            return {"ok": True, "status": r.status_code}
        return r.json()

# ================================ READ TOOLS ===================================

def read_tool():
    """Register a text-only read with a final wire budget; preserve direct-call APIs."""
    def register(fn):
        @functools.wraps(fn)
        async def wrapped(*args, **kwargs):
            started = time.monotonic()
            try:
                data = await fn(*args, **kwargs)
                bounded = bound_read(data, READ_MAX_BYTES, tool_name=fn.__name__)
                text = read_json(bounded)
            except Exception as exc:
                # API errors can contain arbitrary server text; do not copy it to logs.
                message = str(exc)
                if message.startswith('Nexidion API 409:'):
                    reason = 'Source or index changed. Restart the read without a cursor, at offset 0.'
                elif message.startswith('Nexidion API 403:'):
                    reason = 'Access refused by vault or node policy. Do not retry through other tools.'
                elif message.startswith('Nexidion API 400:'):
                    reason = 'Invalid read parameters or expired/mismatched cursor. Restart without a cursor.'
                else:
                    reason = 'Check access, read parameters, and paged API compatibility.'
                raise RuntimeError(f"{fn.__name__} failed. {reason}") from None
            rows = bounded if isinstance(bounded, list) else next(
                (bounded[k] for k in ('items', 'results', 'assets') if isinstance(bounded, dict)
                 and isinstance(bounded.get(k), list)), [])
            logging.getLogger('nexidion.reads').info(
                'tool=%s bytes=%d items=%d truncated=%s elapsed_ms=%d', fn.__name__,
                len(text.encode('utf-8')), len(rows),
                isinstance(bounded, dict) and bounded.get('truncated', False),
                int((time.monotonic() - started) * 1000))
            return CallToolResult(content=[TextContent(type='text', text=text)])
        mcp.tool(structured_output=False)(wrapped)
        return fn
    return register
@read_tool()
async def whoami() -> Any:
    """Which Nexidion user am I acting as? Useful to confirm whose vaults and
    permissions these tools are operating under."""
    return await _request("GET", "/api/auth/me")

@read_tool()
async def list_vaults() -> Any:
    """List all vaults you can access (id, name, ...)."""
    return await _request("GET", "/api/vaults/")

@read_tool()
async def get_vault(vault_id: int) -> Any:
    """Get details/metadata for a single vault by id."""
    return await _request("GET", f"/api/vaults/{vault_id}")

@read_tool()
async def list_nodes(vault_id: int, format: str = "page", include_quarantined: bool = False,
                     parent_id: str | None = None, limit: int = 20, cursor: str | None = None) -> Any:
    """Browse one level only for an explicit overview, not when selecting a vault.
    Omit parent_id for roots; set it to a returned ID for children. limit 1..50.
    Returns items (id, parent_id, title, has_children), returned, truncated, next_cursor.
    Resume with the same parent/filter and next_cursor. Titles may be marked shortened.
    Legacy format='tree' and 'list' are bounded aliases for 'page'; neither loads
    descendants or full notes. Search by topic instead when you have a question."""
    if format not in ('page', 'tree', 'list'):
        raise ValueError("format must be page, tree, or list.")
    return await _request("GET", f"/api/vaults/{vault_id}/nodes/", params={
        "format": "page", "include_quarantined": str(include_quarantined).lower(),
        "limit": limit, **({'parent_id': parent_id} if parent_id else {}),
        **({'cursor': cursor} if cursor else {}), "max_bytes": READ_MAX_BYTES,
    })

@read_tool()
async def get_node(vault_id: int, node_id: str, version: int | None = None,
                   include_quarantined: bool = False) -> Any:
    """Read the first bounded passage of a known node. Prefer read_node_passage for
    offsets and continuation. Optional version selects a historical version; continue
    it with read_node_passage(historical=true). Returns exact source content, start_char,
    end_char, content_chars, truncated and next_offset; never assume a full note."""
    params: dict[str, Any] = {"include_quarantined": str(include_quarantined).lower(),
                              "format": "passage", "max_bytes": READ_MAX_BYTES}
    if version is not None:
        params["version"] = version
        params['historical'] = 'true'
    return await _request("GET", f"/api/vaults/{vault_id}/nodes/{node_id}", params=params)


@read_tool()
async def read_node_passage(vault_id: int, node_id: str, offset: int = 0, length: int = 2000,
                           version: int | None = None, include_quarantined: bool = False,
                           historical: bool = False) -> Any:
    """Read exact source text for a known ID, starting at a Unicode character offset.
    length 1..20000 is a requested maximum; byte limits may shorten it. Continue at
    next_offset with the returned version (required after offset 0). A version change
    returns an error: restart at 0 to use the new source. null next_offset means EOF.
    Search matches use these same character offsets and versions. Set historical=true
    with an explicit version to read immutable historical source instead of checking
    that the current version is unchanged."""
    params = {"format": "passage", "offset": offset, "length": length,
              "include_quarantined": str(include_quarantined).lower(), "max_bytes": READ_MAX_BYTES}
    if version is not None:
        params['version'] = version
    if historical:
        if version is None:
            raise ValueError('historical requires a version.')
        params['historical'] = 'true'
    return await _request("GET", f"/api/vaults/{vault_id}/nodes/{node_id}", params=params)

@read_tool()
async def search(vault_id: int, query: str, limit: int = 3, snippet_length: int = 250,
                 max_snippets: int = 1, include_content: bool = False,
                 include_summary: bool = False, subtree_root_id: str | None = None,
                 content_kind: str | None = None, authority: str | None = None,
                 include_quarantined: bool = False, cursor: str | None = None) -> Any:
    """Full-text search a vault (title + content + AI summary), ranked.

    Each hit carries `matches`: verbatim passages from the node's CURRENT content with
    start_char/end_char, heading_path and version. Treat those as the evidence and the
    ai_summary only as a navigation aid — it may be stale or interpretive. When
    `summary_only` is true the node matched through its summary alone; read the node
    before relying on it. Returns results, returned, truncated and next_cursor.
    Resume with the same query/filters and cursor. Content/summary opt-ins remain
    bounded previews: read_node_passage provides the rest. limit 1..50."""
    params: dict[str, Any] = {
        "q": query, "limit": limit, "snippets": "true",
        "snippet_length": snippet_length, "max_snippets": max_snippets,
        "include_content": str(include_content).lower(),
        "include_summary": str(include_summary).lower(),
        "include_quarantined": str(include_quarantined).lower(),
        "format": "page", "max_bytes": READ_MAX_BYTES,
    }
    for key, value in (("subtree_root_id", subtree_root_id), ("content_kind", content_kind),
                       ("authority", authority), ("cursor", cursor)):
        if value:
            params[key] = value
    return await _request("GET", f"/api/vaults/{vault_id}/nodes/full-search", params=params)

@read_tool()
async def find_node_by_title(vault_id: int, title: str,
                             include_quarantined: bool = False) -> Any:
    """Find one node by (near-)exact title, returning a bounded first passage.
    Check CLAUDE.md when selecting a vault. If truncated, follow read_node_passage
    with the returned version and next_offset to finish its working instructions."""
    return await _request("GET", f"/api/vaults/{vault_id}/nodes/", params={
        "title": title, "include_quarantined": str(include_quarantined).lower(),
        "format": "page", "max_bytes": READ_MAX_BYTES,
    })

@read_tool()
async def get_node_versions(vault_id: int, node_id: str,
                            include_quarantined: bool = False, limit: int = 20,
                            cursor: str | None = None) -> Any:
    """Page through version metadata, newest first, without note bodies.
    Follow next_cursor with the same node. Read a selected item with get_version,
    passing its id as version_id (its version number is a separate field)."""
    return await _request("GET", f"/api/vaults/{vault_id}/nodes/{node_id}/versions", params={
        "include_quarantined": str(include_quarantined).lower(),
        "format": "page", "limit": limit, "max_bytes": READ_MAX_BYTES,
        **({'cursor': cursor} if cursor else {}),
    })

@read_tool()
async def get_version(vault_id: int, node_id: str, version_id: int,
                      include_quarantined: bool = False, offset: int = 0, length: int = 2000) -> Any:
    """Read a bounded passage of one historical version by its database version ID.
    Continue with next_offset as offset and the same version_id. Current node access
    policies still apply to historical versions."""
    return await _request("GET", f"/api/vaults/{vault_id}/nodes/{node_id}/versions/{version_id}", params={
        "include_quarantined": str(include_quarantined).lower(),
        "format": "passage", "offset": offset, "length": length, "max_bytes": READ_MAX_BYTES,
    })

@read_tool()
async def bulk_get_nodes(vault_id: int, node_ids: list[str],
                         include_quarantined: bool = False, cursor: str | None = None) -> Any:
    """Read bounded first passages for 1..20 known IDs. For discovery, use search.
    Returns items and next_cursor; continue with the same IDs and cursor. Individual
    notes may have next_offset: read their remaining source with read_node_passage."""
    if not 1 <= len(node_ids) <= 20:
        raise ValueError('Supply between 1 and 20 node IDs.')
    return await _request("POST", f"/api/vaults/{vault_id}/nodes/bulk-get",
                          params={"format": "page", "max_bytes": READ_MAX_BYTES}, json={
        "node_ids": node_ids, "include_quarantined": include_quarantined, "cursor": cursor,
    })

@read_tool()
async def list_node_assets(vault_id: int, node_id: str, include_quarantined: bool = False) -> Any:
    """List the images embedded in a node (current content and summary), in document
    order: asset_id, alt_text, caption, mime_type, dimensions, byte size, source page.
    Fetch one with get_node_asset to actually see it."""
    return await _request("GET", f"/api/vaults/{vault_id}/nodes/{node_id}/assets", params={
        "include_quarantined": str(include_quarantined).lower(),
    })

@mcp.tool()
async def get_node_asset(vault_id: int, node_id: str, asset_id: str, max_px: int = 1024,
                         include_quarantined: bool = False) -> Image:
    """Return an image embedded in a node so you can look at it. The image is
    downscaled so its longer side is at most max_px (64..2048). Only assets the node
    currently embeds are reachable, under that node's access policy."""
    data, content_type = await _request(
        "GET", f"/api/vaults/{vault_id}/nodes/{node_id}/assets/{asset_id}", raw=True,
        params={"representation": "preview", "max_px": max(64, min(int(max_px), 2048)),
                "include_quarantined": str(include_quarantined).lower()})
    return Image(data=data, format="jpeg" if "jpeg" in content_type else "png")

@read_tool()
async def get_context_bundle(vault_id: int, node_id: str, depth: int = 1,
                             include_parent: bool = True, include_children: bool = True,
                             include_outlinks: bool = True, include_backlinks: bool = True,
                             include_content: str = "snippets", snippet_chars: int = 350,
                             include_summaries: bool = False, max_items: int = 4,
                             max_chars: int = 3000, include_quarantined: bool = False) -> Any:
    """Load a node together with its graph neighbourhood in one call: parent, children,
    [[wiki-link]] outlinks and backlinks, breadth-first up to `depth` (max 3).

    Every item says how it was reached (relation, distance, relation_from), which
    version it is, whether its summary is current, and — for links — the text around
    the link (link_context). Content is original text: include_content = none |
    snippets (first snippet_chars of each node) | full, within a total max_chars
    budget. No synthesis is done: which node is right is yours to judge. `truncated`
    and `omitted_count` say when the limits cut something off."""
    return await _request("GET", f"/api/vaults/{vault_id}/nodes/{node_id}/context", params={
        "depth": depth, "include_parent": str(include_parent).lower(),
        "include_children": str(include_children).lower(),
        "include_outlinks": str(include_outlinks).lower(),
        "include_backlinks": str(include_backlinks).lower(),
        "include_content": include_content, "snippet_chars": snippet_chars,
        "include_summaries": str(include_summaries).lower(),
        "max_items": max_items, "max_chars": max_chars,
        "include_quarantined": str(include_quarantined).lower(),
        "include_assets_metadata": "false",
        "max_bytes": READ_MAX_BYTES,
    })

@read_tool()
async def search_context_bundle(vault_id: int, query: str, seed_limit: int = 2, depth: int = 1,
                                max_items: int = 4, max_chars: int = 3000,
                                include_content: str = "snippets", subtree_root_id: str | None = None,
                                include_quarantined: bool = False) -> Any:
    """Answer 'read everything relevant to X' in one call: search for up to seed_limit
    seed nodes (with their verbatim matches), then add each seed's parent, children,
    outlinks and backlinks up to `depth`. Seeds have relation 'seed'; every other item
    says which node reached it and how. Bounded by max_items/max_chars; `truncated`
    says when something was cut. Nothing is summarised — you do the synthesis."""
    params: dict[str, Any] = {
        "q": query, "seed_limit": seed_limit, "depth": depth, "max_items": max_items,
        "max_chars": max_chars, "include_content": include_content,
        "include_quarantined": str(include_quarantined).lower(),
        "include_summaries": "false", "snippet_chars": 350,
        "max_bytes": READ_MAX_BYTES,
    }
    if subtree_root_id:
        params["subtree_root_id"] = subtree_root_id
    return await _request("GET", f"/api/vaults/{vault_id}/nodes/context-search", params=params)

@read_tool()
async def list_tasks(vault_id: int, status: str | None = None, limit: int = 20,
                     include_quarantined: bool = False) -> Any:
    """List AI agent tasks for a vault. Optional status: pending/processing/completed/failed."""
    params: dict[str, Any] = {
        "vault_id": vault_id, "limit": limit,
        "include_quarantined": str(include_quarantined).lower(),
    }
    if status:
        params["status"] = status
    return await _request("GET", "/api/tasks", params=params)

@read_tool()
async def get_task(task_id: str, include_quarantined: bool = False) -> Any:
    """Get one AI agent task (status, logs, result) by its id."""
    return await _request("GET", f"/api/tasks/{task_id}", params={
        "include_quarantined": str(include_quarantined).lower(),
    })

# ================================ WRITE TOOLS ==================================
@mcp.tool()
async def create_node(vault_id: int, title: str, content: str = "", parent_id: str | None = None) -> Any:
    """Create a new node in a vault. Optional parent_id nests it under another node."""
    body: dict[str, Any] = {"title": title, "content": content}
    if parent_id is not None:
        body["parent_id"] = parent_id
    return await _request("POST", f"/api/vaults/{vault_id}/nodes/", json=body)

@mcp.tool()
async def update_node(vault_id: int, node_id: str, title: str | None = None, content: str | None = None) -> Any:
    """Update a node's title and/or content. Always creates a new version."""
    body: dict[str, Any] = {}
    if title is not None:
        body["title"] = title
    if content is not None:
        body["content"] = content
    return await _request("PUT", f"/api/vaults/{vault_id}/nodes/{node_id}", json=body)

class ContentReplacement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    old_text: str = Field(min_length=1, description="Exact literal text in the original content.")
    new_text: str = Field(description="Replacement text; empty string deletes the match.")
    expected_matches: int = Field(gt=0, strict=True, description="Required number of non-overlapping matches.")


@mcp.tool()
async def patch_node(vault_id: int, node_id: str,
                     expected_version: Annotated[int, Field(strict=True, gt=0)],
                     replacements: Annotated[list[ContentReplacement], Field(min_length=1)],
                     dry_run: bool = False) -> Any:
    """Patch content without resending the full node. Read get_node's version first.

    All old_text matches are literal and case-sensitive in the ORIGINAL content:
    new_text is not searched again. Overlapping replacements, a stale version, or
    any unexpected match count abort the entire patch. dry_run returns a unified
    diff and match counts without saving; applying returns the new version without
    the full content. One changed patch creates one historical version. Existing
    vault permissions, node write locks and protected sources apply to both modes.
    """
    return await _request("PATCH", f"/api/vaults/{vault_id}/nodes/{node_id}/patch", json={
        "expected_version": expected_version,
        "replacements": [item.model_dump() for item in replacements],
        "dry_run": dry_run,
    })


@mcp.tool()
async def move_node(vault_id: int, node_id: str, parent_id: str | None) -> Any:
    """Move a node under a new parent. parent_id=null moves it to the top level."""
    return await _request("PATCH", f"/api/vaults/{vault_id}/nodes/{node_id}/move", json={"parent_id": parent_id})

@mcp.tool()
async def set_summary(vault_id: int, node_id: str, ai_summary: str) -> Any:
    """Set the AI-summary block on a node."""
    return await _request("PATCH", f"/api/vaults/{vault_id}/nodes/{node_id}/summary", json={"ai_summary": ai_summary})

@mcp.tool()
async def create_task(vault_id: int, instruction: str, context_node_ids: list[str] | None = None) -> Any:
    """Queue an AI agent task. The Nexidion task-runner picks it up and acts on the
    vault (summarize, reorganize, draft nodes...) per the natural-language instruction.
    Optionally pin context_node_ids for the agent to focus on."""
    return await _request("POST", "/api/tasks", json={
        "vault_id": vault_id,
        "instruction": instruction,
        "context_node_ids": context_node_ids or [],
    })


async def delete_node(vault_id: int, node_id: str) -> Any:
    """DESTRUCTIVE: permanently delete a node (and its versions). Prefer confirming
    with the user first."""
    return await _request("DELETE", f"/api/vaults/{vault_id}/nodes/{node_id}")

# Local-only: never reachable from the public connector.
if not HTTP_MODE:
    mcp.tool()(delete_node)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        import asyncio
        async def _t():
            v = await _request("GET", "/api/vaults/")
            print(f"selftest OK: {len(v)} vaults, user={USERNAME}, base={BASE_URL}")
        asyncio.run(_t())
    elif HTTP_MODE:
        mcp.run(transport="streamable-http")
    else:
        mcp.run(transport="stdio")
