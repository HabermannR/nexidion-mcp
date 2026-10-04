# Nexidion MCP 1.4.0 — Safe targeted content patches

- Add `patch_node(vault_id, node_id, expected_version, replacements, dry_run=false)`
  to edit exact text without resending a node's full content.
- Each replacement supplies `old_text`, `new_text`, and `expected_matches`.
  Matching is literal and case-sensitive against the original content.
- A stale version, unexpected match count, or overlapping replacements aborts
  the entire patch. Existing access policies, write locks, and protected sources
  continue to apply.
- Dry-run returns a unified diff and match counts without saving. A changed patch
  saves one version and returns its version number; unchanged patches create no
  history entry.
- Available over stdio and HTTP. Existing tools remain compatible; HTTP still
  excludes `delete_node`.

Requires **Nexidion 4.3.3 or later**. Upgrade the application before the connector.
Reconnect the MCP client if it still shows the old tool list.

Docker: `rhabermann/nexidion-mcp:v1.4.0` for Linux AMD64 and ARM64.
