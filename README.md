# Community Bridge · local UI demo

Use `main` for the headless assessment. This branch adds a React interface and a localhost bridge that calls the same MCP tools as the command-line demo.

## Launch the browser demo

From the repository root with Node.js 22 or 24, npm, uv and Python 3.12 installed, run

```sh
uv sync --locked --python 3.12
npm ci --prefix ui
npm run build --prefix ui
uv run --locked python -m assistance.web_api
```

Open [Community Bridge](http://127.0.0.1:8000). Choose Case Worker and submit a $300 request (30000 cents). Switch to Program Manager to approve it, then Finance Officer to pay it. With fresh fixtures, $9,700 remains available after both approval and payment.

The UI initializes its own `.data/ui-demo.db` on first launch. **Reset Fixtures** clears only this demo database. It ignores the backend DB_PATH. The role selector simulates staff identities and provides no HTTP authentication. Keep the demo on localhost with synthetic data.

## Headless workflow

A local MCP server for emergency assistance. Approval reserves money. Payment transfers that reservation from committed to paid, so the available balance stays the same.

[Current specification and test mapping](SPEC.md) · [Original plan and examples](docs/initial-spec.md) · [Database schema](assistance/schema.sql)

## Run the demo and tests

From the repository root, use uv with Python 3.12 and SQLite 3.37 or newer. Runtime and test dependencies are pinned in [pyproject.toml](pyproject.toml) and [uv.lock](uv.lock).

```sh
uv sync --locked --python 3.12
uv run --locked python -m assistance.demo
uv run --locked pytest -q
```

The demo seeds its own temporary database, discovers nine tools and starts separate worker, manager and finance processes. It ignores the persistent database even when DB_PATH is set. Run it repeatedly without resetting anything.

| John's $300 rent request | Committed | Paid | Available |
|---|---:|---:|---:|
| Pending | $0 | $0 | $10,000 |
| Approved | $300 | $0 | $9,700 |
| Paid | $0 | $300 | $9,700 |

## Use persistent fixtures

**Reset replaces the application tables at DB_PATH.** Use only a disposable fixture file. The default is `.data/assistance.db` in the project. Run reset once before connecting a client. Normal server startup never seeds or resets.

```sh
uv run --locked python -m assistance.reset
# POSIX shell, for a client that connects over stdio
STAFF_ID=cb_manager uv run --locked python -m assistance.server
```

PowerShell launch command

```powershell
$env:STAFF_ID="cb_manager"
uv run --locked python -m assistance.server
```

The server waits for MCP messages on stdin. Use the demo for a human-readable walkthrough. A desktop MCP client can launch the server directly with this configuration. Replace both absolute paths, using `.venv/Scripts/python.exe` on Windows.

```json
{
  "mcpServers": {
    "community-bridge": {
      "command": "/absolute/path/to/project/.venv/bin/python",
      "args": ["-m", "assistance.server"],
      "env": {
        "STAFF_ID": "cb_manager",
        "DB_PATH": "/absolute/path/to/project/.data/assistance.db"
      }
    }
  }
}
```

| Nonprofit | Submit | Approve or reject | Record payment |
|---|---|---|---|
| Community Bridge | cb_worker | cb_manager | cb_finance |
| River Aid | ra_worker | ra_manager | ra_finance |

All roles can read their own nonprofit's data. Only the trusted launcher selects staff. Restart to switch identity. For example, call `list_funds`, then `get_fund_summary` with `{"fund_id":"cb_rent"}` as cb_manager.

## Verification and AI assistance

**145 tests passed on this branch** (143 on main plus two bridge tests) on Linux with Python 3.12.16, SQLite 3.55.0 and the locked dependencies. The demo regression first failed against a populated database, then passed twice with the original file unchanged. See [§5](SPEC.md#5-acceptance-and-traceability) for requirement coverage.

| Prompt excerpt | AI contribution | Independent check |
|---|---|---|
| “what is the requirement” | Derive balances from Approved and Paid rows | Compare the brief's $9,700 result with the demo and the three-participant test's fixed expected balances. |
| “implementing and testing” | Lock before checking funds and guard the state update | Two independent connections race for $500. The tests require one approval and one funding refusal, then inspect the rows directly. |
| “make all the required changes, test them” | Isolate demo fixtures after a second run left a Pending row | The regression checks successful runs and compares database bytes before and after each run. |

**Estimated active time** is approximately 125 minutes, including about 120 minutes of prior planning, AI interaction, development and testing, plus roughly five minutes for this revision and verification.

**Limits and next priorities.** SQLite serializes writers across funds. If contention grows, evaluate per-fund locking in PostgreSQL. Before remote use, replace fixture selection with OAuth and membership checks as described in the specification. No HTTP service, real payments or external identity provider were tested.
