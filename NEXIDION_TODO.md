# Nexidion TODO — keep MCP reads small and resumable

**Goal** — A client can browse a large vault, find evidence and read the rest on demand without sending the entire vault to the model.

One Llama Chat turn went from 5,589 tokens to a 296,386-token request after Nexidion calls. The new local 65,536-token window still cannot hold that request. The browser now limits tool text before inference, but still downloads the full response. Put the limits in the Nexidion API and MCP tools so they benefit every client.

**Local release preparation (2026-12-15):** Nexidion 4.3.4 / MCP 1.5.0 are prepared
as a maintenance update. The human UI keeps its legacy REST shapes; MCP uses
bounded pages and passages. Local AMD64 and ARM64 candidates were built and tested
together with PostgreSQL 18 (ARM64 under emulation). Both traversed all 2,402
visible fixture nodes in 542 authenticated tool calls; the largest tool text was
5,120 bytes and the largest raw tool response 5,679 bytes. OAuth restart retention,
stdio actor exchange, policy filtering, and exact passages passed. Final bootstrap
and metadata-preview fixes were retested on both architectures.

Docker test images passed 434 backend and 38 MCP tests; 10 frontend tests,
lint/build, locked-runtime audits, and actual-image Python audits passed. npm and
Python audits report zero known vulnerabilities. See `README.md`,
`../Nexidion/docs/paged_reads.md`, and
`../Nexidion/docs/RELEASE_VERIFICATION_4.3.4.md`. No image was published and no
production service was changed. Llama.cpp at Windows loopback was unreachable;
model/browser/Cloudflare acceptance remains pending.

## P0 — Page the index at the source

- [x] In the REST handler for `GET /api/vaults/{vault_id}/nodes/`, add a compact, paginated query. Apply access and quarantine filters **before** sorting, counting and paging. Fetch only the requested page from storage.
- [x] Expose the query through `list_nodes` in the MCP server's `server.py`. Support `parent_id`, `limit` and an opaque `cursor`. Start at the vault root, one level at a time. Suggest 20 items by default, at most 50, subject to the byte limit below.
- [x] Return `id`, `parent_id`, `title` and `has_children` for visible nodes. Omit note bodies, summaries, permission records and nested descendants. Preserve complete IDs. Mark shortened titles.
- [x] Return `items`, `returned`, `truncated` and `next_cursor`. Use a stable order with ID as the tie-breaker. Resume after the last item actually returned. Bind cursors to the vault, filter and requesting identity. Recheck access on each page.
- [x] Document compatibility for current `format="tree"` and `format="list"` consumers; prevent whole-vault responses through either MCP legacy option.
- [ ] Migrate installed MCP clients to the documented page/passage envelopes before publishing and deliberately deploying the coordinated app/MCP release.

## P1 — Make targeted reading the default

- [x] Give `search` a small default response. Start with `limit=3`, `max_snippets=1`, `snippet_length=250`, `include_summary=false` and `include_content=false`. Return IDs, titles, versions and source offsets with verbatim snippets. Support a follow-up page.
- [x] Reuse the existing `search_context_bundle` and `get_context_bundle` tools. Try `depth=1`, `max_items=4` and `max_chars=3000` for compact responses. Keep the existing truncation metadata.
- [x] Add a bounded passage read for a known node, with a starting character offset, length, version and next offset. Detect version changes between requests. Limit `bulk_get_nodes` by both item count and total response size.
- [x] Explain the workflow in tool descriptions. Search by topic, browse a single level for an overview, then read a selected passage. Keep the exposed defaults consistent with actual behavior.

## P1 — Enforce a shared response budget

- [x] Measure the UTF-8 bytes of the final serialized tool text, including metadata and pagination. Start with a configurable **5 KiB** target to fit the local 6 KiB per-result guard. Reserve space for continuation fields before adding items.
- [x] Stop at complete records or Unicode character boundaries. For an oversized first item, return its ID and a bounded preview with a way to continue. Never cut a JSON document or repeat an empty page indefinitely.
- [x] Apply limits to read results only. Keep write behavior and approvals unchanged. Record tool name, response size, item count, truncation and elapsed time without recording note text, queries or credentials.

## Acceptance tests

- [x] Use a synthetic vault with at least 2,400 nodes, deep branches, duplicate titles, restricted subtrees, multilingual text and an oversized single note. Check every page against the byte budget.
- [x] Walk the complete visible index without duplicates or missing IDs on a stable vault. Test stale cursors, changed permissions and attempts to reuse a cursor across vaults.
- [x] Verify a search followed by a passage read returns the exact requested source text. Confirm follow-up pages reconstruct a long note at a fixed version.
- [ ] Run through the authenticated Cloudflare MCP endpoint and Llama Chat. Check the raw response size **before** the browser guard and the prompt size after it. Verify the server never fetched a whole vault for a one-page request.
- [ ] Track any recurring HTTP connection failures separately from oversized prompts. Compare time and HTTP status for the MCP request, proxy and origin using a request ID.
- [ ] In Llama Chat, preflight the complete prompt token budget (including schemas, arguments, attachments and non-tool history) and reserve output space. Per-result limits alone cannot bound an entire conversation.
