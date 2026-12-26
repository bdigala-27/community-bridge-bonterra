# Community Bridge | Emergency Assistance Funding MCP Server

Local, headless Model Context Protocol (MCP) server for nonprofit staff tracking emergency assistance funds.
The authoritative specification is [SPEC.md](SPEC.md), preserved untouched in root commit `431c4a5`.

## Setup and Commands

Environment verified: **Python 3.12.16**, **SQLite 3.55.0** (`STRICT` tables enabled; requires ≥ 3.37), **mcp 1.30.0**, **pydantic 2.14.4**, **pytest 9.2.0**, **uv 0.14.0**.
Direct dependencies are pinned exactly in [pyproject.toml](pyproject.toml); all 37 transitive packages are locked in [uv.lock](uv.lock).

```bash
uv sync --locked --python 3.12
uv run --locked python -m assistance.reset
uv run --locked pytest -q
uv run --locked python -m assistance.demo
```

Standalone stdio server:

```bash
# POSIX
STAFF_ID=cb_worker uv run --locked python -m assistance.server
```

```powershell
# Windows PowerShell
$env:STAFF_ID="cb_worker"; uv run --locked python -m assistance.server
```

> On Windows environments where `uv` is installed with `pip install --user uv` and not on `PATH`, prefix commands with `python -m uv`.

## Architecture & Traceability

| Module | Responsibility |
|---|---|
| [assistance/contracts.py](assistance/contracts.py) | Strict Pydantic v2 models (`extra="forbid"`, `strict=True`), exact ID/cents/purpose rules, object-rooted `oneOf` output JSON Schemas |
| [assistance/server.py](assistance/server.py) | Low-level MCP `Server` with single 9-tool registry, handler-level validation, `jsonschema` output check, `McpError` for unknown tools, stderr-only logs |
| [assistance/auth.py](assistance/auth.py) | Reads `STAFF_ID` once from trusted launcher env, validates against `staff` table, exits nonzero before handshake if invalid/missing |
| [assistance/service.py](assistance/service.py) | Role check before lookup, `org_id` scoping, state machine, explicit `BEGIN IMMEDIATE` transactions, idempotency, balance computation |
| [assistance/db.py](assistance/db.py), [assistance/schema.sql](assistance/schema.sql), [assistance/reset.py](assistance/reset.py) | Parameterized SQL, SQLite `STRICT` tables, composite `(org_id, id)` foreign keys, status pair `CHECK` constraints, `mode=rw` existing-DB opening, explicit destructive fixture reset |
| [assistance/demo.py](assistance/demo.py) | Real MCP SDK client (`ClientSession` + `stdio_client`) spawning separate `cb_worker`, `cb_manager`, and `cb_finance` subprocesses |

| Req | Tests | What is verified |
|---|---|---|
| R1 | [tests/test_access.py](tests/test_access.py) | Full 2-org × 3-role × 9-tool permission matrix (role checked before lookup), identical `NOT_FOUND` for foreign vs absent IDs, list sorting/no leaks, cross-org DB FK constraints, bad `STAFF_ID`/missing `DB_PATH` nonzero exit with empty stdout |
| R2, R6 | [tests/test_create.py](tests/test_create.py) | Valid cents boundaries (`1, 10, 20, 1050`; `10+20=30`), rejected invalid amounts (`0, -1, 0.1, 300.0, 1.5, true, false, "300", null, missing, 10^12+1`), trimmed purpose `1..500`, extra/spoofed fields (`role`, `org_id`, `staff_id`, `status`, `paid_by`, `amount_cents`), instruction-like purpose treated as data, replay after approval, `KEY_CONFLICT`, cross-org key isolation |
| R3, R4, R5 | [tests/test_lifecycle.py](tests/test_lifecycle.py) | Appendix A2 3-participant story verified against hardcoded constants, second fund isolation in same org, full 4×3 state transition matrix with full DB snapshots before/after failures, exact balance vs 1¢ over, metadata pairs, lost payment retry, injected rollback before `COMMIT`, DB status pair `CHECK` constraints |
| R3, R6 | [tests/test_race.py](tests/test_race.py) | `Barrier(2)` races with independent connections on temp files (5× each): equal `$300/$300`, unequal `$400/$300` vs `$500` `ra_rent`, approve vs reject, concurrent payment, plus `BEGIN IMMEDIATE` contention returning `BUSY` (`retryable=true`) and retry success |
| R1–R7 | [tests/test_mcp.py](tests/test_mcp.py) | Real stdio demo + restart persistence check, Appendix A1 end-to-end story (including `reject_request` scenario), `INVALID_INPUT`/`FORBIDDEN`/unknown-tool `-32601`, `jsonschema` validation against discovered `outputSchema`, `structuredContent` matching JSON text and `isError` |

## R3 Flow & Balance Invariant

`approve_request` flows from `server.py` (strict input validation) → `service.require_role(actor, {"manager"})` (before any DB query) → `BEGIN IMMEDIATE` → scoped lookup (`WHERE org_id = ? AND id = ?`) → single-statement `LEFT JOIN` summary (`committed = SUM(Approved)`, `paid = SUM(Paid)`, `available = allocation - committed - paid`) → `available >= amount_cents` check → conditional `UPDATE ... WHERE org_id = ? AND id = ? AND status = 'Pending'` verifying `rowcount == 1` → `COMMIT`.

**Why payment leaves `available_cents` unchanged:** approving moves `amount_cents` from `available` to `committed`. Recording payment moves the same `amount_cents` from `committed` to `paid`; because `available = allocation - committed - paid`, the sum `committed + paid` is unchanged.

## Actual Verification Results

Working tree (Python 3.12.16, SQLite 3.55.0):

```text
Reset complete: C:\Users\dilee\Downloads\Bonterra\.data\assistance.db
139 passed in 35.24s
Request ID: 8976fda3-6a58-4ff7-ae7c-a664779327f6 (key: demo-john-0100f6bc96)
State          Committed      Paid     Available (USD cents)
Pending                0         0     1,000,000
Approved          30,000         0       970,000
Paid                   0    30,000       970,000
```

Clean checkout extracted via `git archive HEAD` into an isolated directory and run with `python -m uv ... --offline`:

```text
Installed 37 packages in 5.57s
139 passed in 41.07s
Request ID: b0c5fa8e-9ee5-45db-b45f-dc878a3ba925 (key: demo-john-5777b390f5)
State          Committed      Paid     Available (USD cents)
Pending                0         0     1,000,000
Approved          30,000         0       970,000
Paid                   0    30,000       970,000
```

## Git History

- `431c4a5` — `chore: preserve initial specification v1.1 (SPEC.md)`
- `9e4fbc1` — `feat: add schema, auth, reset, and locked Python 3.12 dependencies`
- `45c92e0` — `feat: implement service, stdio MCP server, demo, and full test suite`

## Known Limitations & Interview Notes

- **Workspace source note:** `Bonterra_SPEC.md` was not present on disk in the empty workspace; the provided specification text was saved verbatim as [SPEC.md](SPEC.md) in the initial commit before writing code.
- **SQLite writer serialization:** `BEGIN IMMEDIATE` serializes writes across all funds in one DB file. Acceptable here; production multi-fund throughput would move to PostgreSQL with per-fund locking.
- **Local trusted launcher:** `STAFF_ID` is trusted from process env. Production HTTP deployment would follow SPEC §2 (OAuth 2.0 + PKCE, JWT/JWKS validation, `(issuer, subject)` mapping, scope + role checks).
- **Partial payments (out of scope):** would require a separate `payments` table (with unique client key per disbursement), keeping `requests` reserved minus `SUM(payments)` as the remaining commitment.
- **Time accounting:** Active implementation + verification in this session took ~10 minutes. Add any prior planning/analysis time spent outside this session when checking the 180-minute cumulative limit.
- **Windows clean-checkout note:** Sandboxed `git clone` failed due to an msys2 `sh.exe` sandbox error (`NtCreateDirectoryObject`), so clean-checkout verification extracted `HEAD` via `git archive --format=zip`.

## AI Interaction Examples (Analysis, Implementation, Verification)

1. **Analysis (spec & environment check)** — *Prompt:* "Read Bonterra_SPEC.md completely... Preserve the initial specification in Git before implementation." *Action:* Checked workspace (`NO_GIT`, no `Bonterra_SPEC.md` file, Python 3.11.9 only, no `uv`). Saved the provided spec verbatim as `SPEC.md`, committed it alone as root commit `431c4a5`, installed `uv 0.14.0`, and installed Python 3.12.16 before syncing dependencies. *Check:* `git diff --stat 431c4a5 -- SPEC.md` confirmed zero edits to the initial spec.
2. **Implementation (SDK error handling boundary)** — *Prompt:* "Implement every requirement from R1 through R7... Follow the architecture, database and security decisions." *Action:* Inspected `mcp 1.30.0`'s `Server.call_tool` source before writing `server.py`. *Finding & correction:* `Server.call_tool` validates inputs with `jsonschema` by default (bypassing the canonical `INVALID_INPUT` envelope) and catches `McpError` inside its `except Exception` block. Registered the `CallToolRequest` handler directly on `server.request_handlers` so invalid inputs emit our structured `INVALID_INPUT` envelope and unknown tools propagate `McpError(-32601)`.
3. **Verification (editable install & clean checkout check)** — *Prompt:* "Verify installation and execution from a clean checkout." *Action:* Ran `uv sync --locked --python 3.12 --offline`, `reset`, `pytest -q`, and `demo` in an isolated archive of `HEAD`, and probed whether `schema.sql` existed under `.venv/Lib/site-packages/assistance/`. *Finding:* `Test-Path` returned `False` because `uv sync` installs local projects editably; verified `assistance.db.SCHEMA_PATH` resolves to `clean-checkout/assistance/schema.sql` (`True`). All 139 tests and the 3-process stdio demo passed.
#   c o m m u n i t y - b r i d g e - b o n t e r r a  
 