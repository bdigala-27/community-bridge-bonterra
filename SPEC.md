# Community Bridge | Emergency assistance funding

**v1.2 · 26 December 2026** · [Original specification and implementation plan](docs/initial-spec.md) · [Setup and verification](README.md)

Community Bridge tracks USD assistance for existing participants. A case worker records a need, a manager decides whether to reserve funds, and finance records a simulated payment.

## 1. Business contract

| ID | Actor and outcome | Rule |
|---|---|---|
| R1 | Any authenticated staff member finds participants, funds, requests and balances | Return only their nonprofit’s records. All three roles have identical read access. |
| R2 | Case worker submits a request | Require an existing local participant and fund, purpose and positive USD cents. Create Pending even if funds are insufficient. Freeze all submitted fields. |
| R3 | Program manager approves | Pending → Approved only if available ≥ requested. Commit the entire amount atomically. |
| R4 | Program manager rejects | Pending → Rejected. No budget change. |
| R5 | Finance records a simulated payment | Approved → Paid once for the full amount. Move committed to paid. |
| R6 | Staff recover from retries or competing calls | No duplicate requests on key replay, no duplicate financial effects, no overspend. Failed calls change no business data. |
| R7 | Reviewer runs the system locally | Persistent storage, explicit reset, discoverable typed tools, stdio demo and automated end-to-end check. |

Paid and Rejected are terminal. No other transitions, edits or deletes. A second approval, rejection or payment returns `INVALID_STATE`, even by the original actor. After a lost response, read the request to confirm its state. Never silently convert another actor’s action into a fresh success.

**Questions and working assumptions.** Can staff belong to multiple organizations? Use one membership and role per fixture. Can similar applications be legitimate? Yes, distinguish intent by client key. Are rejection notes mandatory? No. Are partial payouts or reversals expected? Exclude both. Use synthetic data only. Omit UI, participant intake, grant applications, banking, external payment failures, cloud deployment, live OAuth, language models, MCP prompts and resources.

## 2. Architecture and trust

Use **Python 3.12**, the official Python MCP SDK (stable 1.x), Pydantic 2, standard-library sqlite3, pytest and uv. Resolve compatible patched versions once, pin direct dependencies exactly in pyproject.toml and commit uv.lock including transitive versions. Require SQLite ≥3.37 for STRICT tables. A single local file supports independent staff processes without a database service. SQLite serializes writers across funds, acceptable for this exercise. Revisit PostgreSQL and per-fund locking if write contention grows.

| Module under assistance/ | Responsibility |
|---|---|
| server.py, contracts.py | SDK stdio server, tool registry, strict models and result conversion. No business decisions. |
| auth.py | Read STAFF_ID once from trusted launcher environment. Resolve immutable actor from staff table. Exit nonzero before serving if missing or unknown. |
| service.py | Check role before lookup, enforce nonprofit scope and state, use the shared write transaction. |
| db.py, schema.sql, reset.py | Parameterized SQL, connection factory, constraints, explicit fixture setup. |
| demo.py | Real SDK client using separate worker, manager and finance subprocesses against one temporary database. |

Read DB_PATH from launcher configuration, default to a shared absolute path under the repo’s ignored .data directory. Open existing DB in read-write mode on startup, fail with reset guidance if absent. Never seed on startup. Reserve stdout for MCP frames in server processes. Send sanitized diagnostics to stderr. Treat every argument and stored string as data. Reject extra fields, including identity overrides. Scope every business query, join and update by the resolved organization. Return identical `NOT_FOUND` for foreign and absent IDs. Fixture selection assumes a trusted local operator who controls the database and environment.

**Future HTTP only.** Publish OAuth protected resource metadata for the existing authorization server. Use HTTPS and authorization code with PKCE for interactive clients. Validate bearer access tokens on every call using trusted issuer metadata, allowed algorithms, JWKS signature, issuer, resource audience, expiry and not-before, or introspect opaque tokens. Map verified (issuer, subject) to active membership server-side. Require both scope and role. Reject invalid tokens with 401 and insufficient permissions with 403. Never forward tokens.

## 3. Storage and consistency

Use the request row as the only source of financial effects. A Paid row is the simulated payment record. This works because payment is full, final and unique. No mutable balance counters or separate payment ledger are needed.

### Relational schema

All fields required unless marked ?. IDs are TEXT. Use STRICT tables, foreign_keys=ON on every connection and UTC ISO timestamps. Every owned table has PRIMARY KEY (org_id,id) and org_id references nonprofits.id. Every owned reference below uses (org_id, referenced_id) as a composite foreign key.

```text
nonprofits(id PK, name)
staff(org_id, id UNIQUE, role CHECK IN [worker, manager, finance])
participants(org_id, id, name)
funds(org_id, id, name, allocation_cents INTEGER [1..10^12])
requests(org_id, id, participant_id -> participants, fund_id -> funds,
         purpose, amount_cents INTEGER [1..10^12], status, client_key,
         created_by -> staff, created_at, decided_by? -> staff, decided_at?,
         paid_by? -> staff, paid_at?, UNIQUE(org_id, created_by, client_key))
INDEX requests(org_id, fund_id, status)
CHECK status       decision pair       payment pair
      Pending      both null           both null
      Approved     both present        both null
      Rejected     both present        both null
      Paid         both present        both present
```

**R3–R6 transaction algorithm.** Use one connection per operation, explicit SQL transactions (isolation_level=None), five-second busy timeout and guaranteed close. Read each summary in one statement, left joining requests by org and fund. Sum only the matching status with zero for empty sets. Keep all arithmetic in integer cents.

```text
committed = SUM(amount_cents where status = Approved)
paid      = SUM(amount_cents where status = Paid)
available = allocation_cents - committed - paid
invariant: available >= 0 and all three buckets sum to allocation_cents

For every write after validation and role check:
  BEGIN IMMEDIATE before reading mutable state
  Create: look up (org, actor, client_key). If found, compare canonical
    participant_id, fund_id, trimmed purpose and amount_cents.
    Same payload -> return current request, including any later state.
    Different payload -> KEY_CONFLICT. Otherwise check both references and insert.
  Transition: fetch scoped row, require expected status.
    Approve only: recompute available on this connection. If short, fail.
    UPDATE status and relevant actor/time WHERE org_id=? AND id=? AND status=?
    Require exactly one changed row. Payment preserves decision metadata.
  Validate result, COMMIT, then respond. On failure roll back if active.
  Lock timeout -> BUSY. Client may retry twice with short backoff and same inputs.
```

A competing writer must wait for the first transaction to finish before it can read and reassess the balance. A process-local mutex would miss callers launched by other MCP clients.

## 4. MCP contract appendix

Register the following descriptions and JSON Schemas via tools/list. Use the SDK’s low-level Server with a single registry mapping names to input model, output model, allowed roles and handler. Generate schemas from Pydantic, forbid extras, use strict validation and validate results explicitly. Use one consistent error mapper. If SDK input validation intercepts calls, use handler-level validation for the same contract.

| Tool | Description and effect | Input | Success data |
|---|---|---|---|
| list_participants | Find all local participants | {} | {participants: Participant[]} |
| list_funds | Find all local funds | {} | {funds: Fund[]} |
| create_request | Submit a Pending request without reserving money | Create | Request |
| approve_request | Reserve the full request if affordable | ByRequest | Request |
| reject_request | Decline a Pending request without spending | ByRequest | Request |
| record_payment | Mark the full approved amount paid | ByRequest | Request |
| get_request | Read one local request and status | ByRequest | Request |
| list_requests | Read local requests, optionally by status | {status?: Status} | {requests: Request[]} |
| get_fund_summary | Read one fund’s current USD balances | {fund_id: ID} | Summary |

```text
ID = string matching ^[A-Za-z0-9_-]{1,64}$   (server generates UUID4 request IDs)
Cents = strict integer 1..1000000000000     (reject bool, float, string)
Balance = strict integer 0..1000000000000
Status = "Pending" | "Approved" | "Rejected" | "Paid"
Participant = {id: ID, name: string}
Fund = {id: ID, name: string, allocation_cents: Cents}
Create = {participant_id: ID, fund_id: ID, purpose: string trimmed to 1..500
          characters, amount_cents: Cents, client_key: ID}
ByRequest = {request_id: ID}
Request = {id: ID, participant_id: ID, fund_id: ID, purpose: string,
           amount_cents: Cents, status: Status, created_at: UTC timestamp}
Summary = {fund_id: ID, currency: "USD", allocation_cents: Cents,
           committed_cents: Balance, paid_cents: Balance, available_cents: Balance}
Output<T> = object with oneOf:
  {ok: true, data: T}
  {ok: false, error: {code: Code, message: string, retryable: boolean}}
Code = INVALID_INPUT | FORBIDDEN | NOT_FOUND | KEY_CONFLICT | INVALID_STATE
       | INSUFFICIENT_FUNDS | BUSY | INTERNAL
```

Use an object root for each output schema. Return the envelope in structuredContent plus identical serialized JSON text, with isError matching failure. Only BUSY is automatically retryable. Map malformed fields, wrong role, missing row, changed key payload, disallowed transition, budget shortfall and lock timeout respectively to the first seven codes. Sanitize unexpected failures as INTERNAL. Leave malformed protocol frames and unknown tools to SDK protocol handling. Lists sort by ID and return empty arrays when appropriate.

## 5. Acceptance and traceability

Reset creates Community Bridge (cb) and River Aid (ra), each with staff IDs prefixed by org (cb_worker, cb_manager, cb_finance and ra_worker, ra_manager, ra_finance), synthetic participants and one fund. Seed cb_p1 (John), cb_p2 (Alice), cb_p3 (David), cb_rent and ra_p1 (Maya), ra_p2 (Sam), ra_rent. Allocate 1,000,000 cents to cb_rent and 50,000 to ra_rent. Start with zero requests.

| IDs | Target code → pytest file under tests/ | Required evidence on fresh fixtures |
|---|---|---|
| R1 | auth, service → test_access.py | All roles can read. Check every disallowed role/write pair. Foreign participant, fund and request IDs fail like missing IDs. Lists never leak. Unknown or absent identity exits before handshake. |
| R2, R6 | contracts, service → test_create.py | Reject 0, negative, 1.5, true, "300", over-limit, blank purpose and extra role. Instruction-like purpose grants nothing. Replay after approval returns same ID. Changed amount conflicts. |
| R3, R4, R5 | service, db → test_lifecycle.py | Exercise every state × action pair. Rejection leaves totals unchanged. Exact balance succeeds, one cent over fails and remains Pending. Repeat approval/payment fails. Snapshot rows before and after each failure. |
| R3, R6 | service, db → test_race.py | Barrier-start two independent connections to one temporary file, each approving 30,000 against ra_rent. Require one success, one INSUFFICIENT_FUNDS, one Pending, committed 30,000, available 20,000. Repeat on fresh files. A lock error alone fails this test. |
| R1–R7 | server, demo → test_mcp.py | Run demo through real stdio, validate discovery and responses, restart and reread Paid. Check invalid inputs and wrong-role errors through MCP too. |

## 6. Implementation gates and revision record

1. Freeze requirements and schemas before code. Review the $300 example against the brief.
2. Implement fixtures, identity and storage. Check restart, failed startup and foreign keys.
3. Implement writes. Inspect SQL and verify state transitions, retries, rollback and races.
4. Register tools. Validate schemas and run the worker, manager and finance flow over stdio.
5. Reproduce from a clean copy. Compare persisted rows with independent expectations and report actual results.

Give the coding agent one gate at a time. Review its diff and tests against the requirement IDs before proceeding. Keep negative tests when a fix changes implementation details.

The initial Git commit `431c4a5` preserves v1.1, including the worked scenarios. In v1.2 the demo owns temporary fixtures so repeated runs cannot change staff records (R7). The submission excludes the optional HTTP role selector to preserve launcher trust (R1). A shared write transaction handles rollback (R6) and worker threads prevent lock waits from blocking the session (R7). The tool schemas and funding rules are unchanged.

### Engineering references

[Python MCP SDK](https://github.com/modelcontextprotocol/python-sdk) · [MCP tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) · [MCP authorization](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization) · [SQLite transactions](https://sqlite.org/lang_transaction.html) · [uv locking](https://docs.astral.sh/uv/concepts/projects/sync/)
