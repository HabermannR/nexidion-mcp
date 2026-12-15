# Synthetic app/MCP image probe

These are the scripts used for the 4.3.4 / 1.5.0 local image verification. They
are manual integration probes, not normal pytest collection. Use only a separately
authorized local Docker test stack. No real vault export or production credential
is needed.

- `seed_fixture.py` runs **inside the app image**, against an empty, already
  migrated PostgreSQL 18 database. It refuses to run unless `DB_HOST` is exactly
  `nexidion-release-postgres` and `DB_NAME` is `nexidion_release_test`.
- `probe_images.py` runs **inside the MCP image**. It refuses ordinary/public
  connector configuration: `NEXIDION_BASE_URL` must be the isolated app container
  `http://nexidion-release-app-amd64:5001` or its `arm64` counterpart. The MCP
  container's public URL for this fixture is `http://localhost:5002`.

Seed a fresh test database once, with the synthetic credentials/configuration
passed to the app container. From this repository, pipe the fixture into a
one-off app container's `python -`; this does not require adding it to the
production image. The fixture creates user `release-check` with the deliberate
test password `fixture-password`, another user's private vault, 2,400 index nodes,
working instructions, one long source note, and hidden/quarantined subtrees.
It is not idempotent and should fail if that fixture already exists.

With matching app and MCP candidate containers running on the isolated network:

```bash
docker exec -i nexidion-release-mcp-amd64 python - < tests/release/probe_images.py
docker restart nexidion-release-mcp-amd64
docker exec -i nexidion-release-mcp-amd64 python - --reuse < tests/release/probe_images.py
```

Repeat against `nexidion-release-mcp-arm64` for ARM64. The full probe completes
OAuth registration and PKCE login, walks all 2,402 visible IDs, measures serialized
tool text and raw HTTP response bytes, verifies exact source passages and policy
denials, and exercises the stdio actor exchange. It writes one synthetic token
inside the container with mode 0600 so `--reuse` can verify state after restart.
No token or note text is included in its JSON summary.

`--quick` runs startup/auth/policy/passage checks plus one bounded index page; its
summary explicitly says `complete_traversal=false`. Use this for a final
bootstrap-only rebuild, not as evidence of a complete index walk.

Remove the dedicated containers, anonymous test volumes, and network afterward.
Retain the tested local candidate images and record their IDs separately from
any later published registry digests. The larger release procedure remains in
Nexidion's `TODO_4.3.4.md` and private infrastructure runbook.
