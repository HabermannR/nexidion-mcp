# Nexidion MCP 1.5.0 — bounded, resumable knowledge reads

**Prepared locally; not published or deployed.** This is a focused maintenance
update coordinated with Nexidion **4.3.4**, not the broader 4.4 platform release.

- Selecting a vault checks its working instructions and waits for a task.
- `list_nodes` returns one level and one page: complete IDs, titles, parent IDs,
  visible-child indicators, and signed continuation cursors. Both legacy format
  options use this bounded path.
- Search defaults to three hits, one short verbatim snippet each, without full
  content or summaries. Follow the returned cursor when more evidence is needed.
- `read_node_passage` returns exact Unicode source slices with offsets, versions,
  and continuation. Current-version changes are conflicts; explicit historical
  reads remain available under current access policies.
- Node reads, batches, history, and graph bundles have small defaults and a final
  serialized text budget: 5120 bytes by default, configurable through
  `NEXIDION_READ_MAX_BYTES` on both app and MCP.
- Read metrics contain sizes/counts/timings, not note text or queries. Write
  operations, approvals, and the HTTP prohibition on deletion retain their behavior.
- Patched dependencies remain on the MCP SDK 1.x line. Resource validation is
  enabled, and runtime/test dependencies are hash-locked for repeatable builds.

## Client migration

Response shapes change deliberately: tree/list and version-history reads return
page envelopes; `get_node` returns a first passage rather than an entire note.
Handle `truncated`, `next_cursor`, and `next_offset`. Read the full working
instructions by continuation when necessary. Advanced options remain available;
more context is retrieved through additional bounded calls.

Upgrade the app to 4.3.4 **before** MCP. Retain the OAuth state volume and existing
configuration. Refresh/reconnect each MCP client so it receives the new tool
descriptions, defaults, and passage tool, then start a fresh test conversation.
The client still needs a complete prompt token budget and reserved answer space.

## Release and rollback

Publish only the official `rhabermann/nexidion-mcp:v1.5.0` AMD64/ARM64 image from
reviewed source, record its manifest digest, and deploy that digest after explicit
authorization. A local candidate tag is not a published release.

For rollback, restore MCP 1.4.0 **before** reverting the app to 4.3.3. Retain the
OAuth state volume. There is no new database migration in the paired app release.
Refresh client schemas again after rollback. Published digests and deployment
backups must be recorded before touching production.
