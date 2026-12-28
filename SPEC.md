# Emergency assistance funding

**v1.3 · 28 December 2026** · [Run and verify](README.md) · [Initial plan, schemas and worked examples](https://github.com/bdigala-27/community-bridge-bonterra/blob/431c4a509e006138300fd2d3ead930265d55ca0c/SPEC.md)

## Business rules

| ID | Actor and outcome | Rule |
|---|---|---|
| R1 | Any authenticated staff member finds participants, funds, requests and balances | Return only their nonprofit’s records. All three roles have identical read access. |
| R2 | Case worker submits a request | Require an existing local participant and fund, purpose and positive USD cents. Create Pending even if funds are insufficient. Freeze all submitted fields. |
| R3 | Program manager approves | Pending → Approved only if available ≥ requested. Commit the entire amount atomically. |
| R4 | Program manager rejects | Pending → Rejected. No budget change. |
| R5 | Finance records a simulated payment | Approved → Paid once for the full amount. Move committed to paid. |
| R6 | Staff recover from retries or competing calls | No duplicate requests on key replay, no duplicate financial effects, no overspend. Failed calls change no business data. |
| R7 | Reviewer runs the system locally | Persistent storage, explicit reset, discoverable typed tools, stdio demo and automated end-to-end check. |

Paid and Rejected are terminal. Every other transition, including repeated approval or payment, returns `INVALID_STATE`. If a response is lost, read the request before retrying.

**Open questions and defaults.** Can staff have several roles or memberships? Assume one of each. Can identical applications be legitimate? Yes, with distinct client keys. Are rejection notes required? Assume no. Use synthetic data only. Exclude intake, grants, editing, partial payments, reversals, banking, UI, cloud deployment and model integration.

## Trust and data ownership

The trusted launcher supplies `STAFF_ID`. [auth.py](assistance/auth.py) resolves the actor once and exits before handshake for missing or unknown staff. [server.py](assistance/server.py) reserves stdout for MCP, logs to stderr and runs synchronous tools in worker threads. Only explicit reset seeds the database.

Check role before lookup. Scope every query and join to the actor’s nonprofit. Return the same `NOT_FOUND` for foreign and absent IDs. Treat prompts and stored text as data. Reject extra input fields, including role and organization overrides.

**Future HTTP deployment.** Publish protected resource metadata for the existing OAuth provider. Use HTTPS and authorization code with PKCE. Validate the access token on each call. For JWTs check the allowed algorithm, trusted issuer’s signing keys, issuer, resource audience, expiry and not-before. Introspect opaque tokens. Map issuer and subject to active membership on the server and require both scope and role. Reject invalid credentials with 401 and insufficient permission with 403.

## Storage and retries

[SQLite schema](assistance/schema.sql) uses STRICT tables, composite nonprofit keys and scoped foreign keys. Each request links a participant and fund to its creator, decision and payment actors with UTC timestamps. A Paid row records the single full payment.

```text
committed = sum of Approved cents for this nonprofit and fund
paid      = sum of Paid cents for this nonprofit and fund
available = allocation - committed - paid >= 0
```

[db.py](assistance/db.py) opens a connection per operation. Every write starts with `BEGIN IMMEDIATE`. A competing approval waits before reading the balance. [service.py](assistance/service.py) checks the current state and funds, updates exactly one row guarded by nonprofit, ID and prior status, then commits. Exceptions roll back. After a five-second lock timeout, retry `BUSY` with backoff and unchanged inputs.

Creation keys are unique per nonprofit and creator. Replay with identical participant, fund, trimmed purpose and cents returns the current request. Changed details return `KEY_CONFLICT`.

## MCP tools and schemas

The [tool registry](assistance/server.py) exposes input and output schemas through `tools/list`. [Strict models](assistance/contracts.py) reject coercion. Lists sort by ID and may be empty.

| Tool | Description and effect | Input | Success data |
|---|---|---|---|
| list_participants | Find all local participants | {} | {participants: Participant[]} |
| list_funds | Find all local funds | {} | {funds: Fund[]} |
| create_request | Submit a Pending request without reserving money | Create | Request |
| approve_request | Reserve the full request if affordable | ByRequest | Request |
| reject_request | Decline a Pending request without spending | ByRequest | Request |
| record_payment | Mark the full approved amount paid | ByRequest | Request |
| get_request | Read one local request and status | ByRequest | Request |
| list_requests | Read local requests, optionally by status | {status?: Status or null} | {requests: Request[]} |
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

Return identical JSON in `structuredContent` and text. Set `isError` on failure. Only `BUSY` is retryable. Invalid fields yield `INVALID_INPUT`, denied roles `FORBIDDEN`, and unaffordable approvals `INSUFFICIENT_FUNDS`. Sanitize unexpected errors as `INTERNAL`. Unknown tools produce protocol errors.

## Acceptance checks

| IDs | Implementation | Tests and expected outcome |
|---|---|---|
| R1 | auth, service | [Access](tests/test_access.py) checks six identities, all role/tool pairs, missing identity and cross-nonprofit isolation. |
| R2, R6 | contracts, service | [Creation](tests/test_create.py) rejects zero and fractional cents. Same-key replay returns one ID. |
| R3–R5 | service, schema | [Lifecycle](tests/test_lifecycle.py) covers all transitions. Exact funds succeed. One cent over leaves the request Pending. |
| R3, R6 | db, service | [Races](tests/test_race.py) require one winner for two $300 approvals against $500. A lock error cannot count as a budget refusal. |
| R1–R7 | server, demo | [MCP](tests/test_mcp.py) checks discovery, error envelopes, the $300 workflow, restart and demo isolation. |

## Implementation plan and changes

Give the agent one stage at a time. Review the diff and independent database assertions before advancing.

1. Freeze the contract and check the brief’s arithmetic.
2. Seed fixtures and verify startup, foreign keys and access boundaries.
3. Implement writes and pass lifecycle, rollback and race tests.
4. Register tools and verify real stdio calls from a clean checkout.

**Revision history.** Commit `431c4a5` saved v1.1 before coding. In v1.2, disposable fixtures fixed repeat demos, the headless branch removed browser identity selection, and shared transactions and worker threads improved rollback and responsiveness. v1.3 consolidates documentation and links the original plan without changing behavior.
