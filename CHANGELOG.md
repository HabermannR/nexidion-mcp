# Changelog

## [1.5.0](docs/releases/1.5.0.md) — 2026-12-15

- Bound serialized read text to 5 KiB by default, including metadata and continuation.
- Page one vault level at a time; legacy tree/list options use the bounded page API.
- Add version-checked source passages and paged search, version history, and batches.
- Selecting a vault checks working instructions without preloading the index.
- Keep advanced retrieval options, writes, approvals, and HTTP delete restrictions.
- Requires Nexidion 4.3.4. Clients expecting full trees or full notes must migrate
  to the documented envelopes and refresh their tool schemas after deployment.
- Stay on MCP SDK 1.x with security fixes; validate the MCP token resource, retain
  existing opaque OAuth state, and lock runtime/test dependencies with hashes.

## [1.4.0](docs/releases/1.4.0.md)

- Add `patch_node` for atomic, literal content replacements guarded by the current
  node version and expected match counts. Dry-run previews a unified diff. Saves
  return the new version without resending the full content.
- Requires Nexidion 4.3.3 or later and its `/nodes/<id>/patch` endpoint. Existing node locks,
  protected sources, and version history remain authoritative.
- Existing tool interfaces are unchanged. Both stdio and HTTP expose the patch
  tool; HTTP continues to exclude `delete_node`.

## 1.3.0

- `search` requests verbatim snippets: each hit carries `matches` (exact text,
  character offsets, heading path, version), `match_sources` and `summary_only`.
  **Behaviour change:** full node content is no longer returned by default; pass
  `include_content=true` for the previous shape. New filters: `subtree_root_id`,
  `content_kind`, `authority`.
- Add `list_node_assets` and `get_node_asset`: images embedded in a node, returned
  as MCP image content (downscaled to `max_px`) through the node's access policy.
- Add `get_context_bundle`: a node's bounded graph neighbourhood with provenance.
- Add `search_context_bundle`: search seeds plus their neighbourhoods in one call.
- OAuth: dynamic client registration only accepts redirect URIs on allowed hosts
  (`MCP_ALLOWED_REDIRECT_HOSTS`, default `claude.ai,claude.com,chatgpt.com`,
  loopback always allowed, `*` disables). Previously anyone could register a
  client with their own redirect URI and phish a user's tokens via the login link.
- OAuth login page names the requesting client and the host that will receive
  access, and HTML-escapes everything it renders.
- Server instructions mention the new tools.
- Tests: tool contracts for the new tools, a schema regression test that every
  read tool exposes `include_quarantined`, and OAuth registration/login-page tests.
- Requires the matching Nexidion backend endpoints (`/nodes/<id>/assets`,
  `/nodes/<id>/context`, `/nodes/context-search`, `full-search?snippets=true`).

## 1.2.0

- Mark HTTP and stdio requests as AI-mediated MCP actors.
- Exchange stdio login tokens for short-lived Nexidion actor tokens.
- Respect AI invisibility, quarantine opt-in, and inherited write locks.
- Forward quarantine opt-in through node and task retrieval tools.
- Add automated authentication and tool-contract tests.
