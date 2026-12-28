# Community Bridge

A local MCP server for emergency assistance. On a $10,000 fund, approving $300 leaves $9,700 available. Paying it moves the same $300 from committed to paid.

[Requirements and tests](SPEC.md) · [Original specification and plan](https://github.com/bdigala-27/community-bridge-bonterra/blob/431c4a509e006138300fd2d3ead930265d55ca0c/SPEC.md) · [Database schema](assistance/schema.sql)

## Quick start

Run from the repository root with uv, Python 3.12 and SQLite 3.37+. [pyproject.toml](pyproject.toml) and [uv.lock](uv.lock) pin dependencies.

```sh
uv sync --locked --python 3.12
uv run --locked python -m assistance.demo
uv run --locked pytest -q
```

The demo discovers nine tools and launches a separate stdio process for each role. It creates a temporary database on every run and leaves your configured database untouched.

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

Restart the server to switch identity. As `cb_manager`, try `get_fund_summary` with `{"fund_id":"cb_rent"}`.

## How a call reaches the database

```mermaid
flowchart TD
    A["Trusted launcher"] -->|"STAFF_ID at startup"| B["Staff lookup"]
    B -->|"Role and nonprofit"| C["MCP server"]
    D["Client over stdio"] --> C
    C --> E["Validate input and check role"]
    E --> F["Read within nonprofit"]
    E --> G["Write within nonprofit and transaction"]
    F --> H[("SQLite")]
    G --> H
```

## Verification and AI assistance

**143 tests passed, zero failures or skips** on Linux with Python 3.12.16 and SQLite 3.55.0. The stdio demo reproduced the balances above. [Acceptance checks](SPEC.md#acceptance-checks) map each requirement to code and tests.

| Task and prompt excerpt | AI suggestion or correction | Evidence |
|---|---|---|
| Analysis · “what is the requirement” | Derive commitments from Approved rows and spending from Paid rows. | The brief predicts $9,700 available at both steps. The demo confirmed it, and the three-participant test checks each balance against fixed values. |
| Implementation · “add all of these complications and examples into the md file” | Acquire the SQLite write lock before reading available funds. | Two connections raced to reserve $300 each from $500. Direct SQL checks confirmed one approval, one pending request and $200 left. |
| Debugging · “make all the required changes, test them” | A second demo run left an extra Pending row. Move the demo to disposable fixtures. | The regression failed before the fix. Afterward, two runs succeeded and the existing database stayed byte-for-byte identical. |

**Active time.** The estimate through the first fixes was 125 minutes, including about 120 minutes for planning, AI interaction, development and testing. Later review and documentation time was not separately recorded.

**Limits and next steps.** SQLite serializes writes across funds. Consider per-fund locks in PostgreSQL if contention grows. Remote authentication and real payments are outside this exercise.
