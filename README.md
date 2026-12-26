# Community Bridge | Emergency Assistance Funding MCP Server

Local, headless Model Context Protocol (MCP) server for nonprofit emergency assistance funding.
See [SPEC.md](SPEC.md) for the authoritative specification (preserved in the initial Git commit).

## Quick Start

```bash
uv sync --locked --python 3.12
uv run --locked python -m assistance.reset
uv run --locked pytest -q
uv run --locked python -m assistance.demo
```

Standalone server (POSIX):

```bash
STAFF_ID=cb_worker uv run --locked python -m assistance.server
```

Standalone server (PowerShell):

```powershell
$env:STAFF_ID="cb_worker"; uv run --locked python -m assistance.server
```
