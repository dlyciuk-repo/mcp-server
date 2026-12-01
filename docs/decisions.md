# Design decisions

Short records of decisions and their reasons. Newest last.

## D1. Zone version per zone, not per record

Any applied change or rollback invalidates every open proposal for the zone (`ZONE_CHANGED`). Simpler to implement and reason about than per-record versions, and stricter: a proposal is never applied to a zone the human did not see.

## D2. M0 spike results (mcp SDK 2.3.0, 2026-12-01)

The spike code lived in `spikes/` and was removed after M4; it is in commit `d8ddd46`. All 21 spike tests passed at the time.

Verified in code:

| Question | Result |
| --- | --- |
| Can a tool elicit on 2026-07-28 (MRTR)? | Yes. A tool parameter `Annotated[ElicitationResult[Confirm], Resolve(fn)]`, where `fn` returns `Elicit(message, Confirm)`. The SDK returns `InputRequiredResult` and resumes on retry. |
| Same code on older clients? | Yes. With a client on 2025-11-25 the SDK sends a classic `elicitation/create` mid-call. No separate code path is needed. Verified in-process and over a real stdio subprocess. |
| `requestState` protection | Built into the SDK (`RequestStateSecurity`): AES-256-GCM (encrypted, not only signed), bound to the method, tool name, a digest of the arguments, the principal, the audience and a TTL. A tampered state, a state reused on the other tool (`apply` vs `rollback`) or on another `change_id` is rejected. |
| How is a bad state rejected? | As a protocol error (`MCPError`, "Invalid or expired requestState"), not as a tool result. No change happens. |
| Checks before the dialog | The resolver runs before the tool body and may return a value instead of `Elicit`. An idempotent replay returns a synthetic accepted outcome, so no dialog is shown. A precheck failure returns a `Blocked(code)` marker that the tool body turns into a structured error. |
| Client without the elicitation capability | The SDK raises a protocol error (`-32021`, missing capability). To return `CONFIRMATION_UNAVAILABLE` as a tool result, the resolver checks `ctx.client_capabilities` itself before returning `Elicit`. |
| Decline, cancel, accept with `confirm: false` | All three reach the tool body as a non-approving outcome on both protocol versions. |
| Annotations and structured output | `@mcp.tool(annotations=ToolAnnotations(...))` and a Pydantic return type give an output schema with `additionalProperties: false`. A resolver parameter is hidden from the input schema. |
| Error results with a stable code | Returning `CallToolResult(is_error=True, structured_content={"code": ...})` works. The success output schema is kept with `-> Annotated[CallToolResult, OutModel]`. `ToolError` gives text only ("Error executing tool X: ..."), so it is not used for our codes. |

Decisions taken from these results:

- **Pin `mcp>=2.3,<3`**; the lockfile holds 2.3.0.
- **No custom HMAC for `requestState`.** Use `RequestStateSecurity(keys=[key], ttl=300, bind_principal=<customer_id>)`. The key (min. 32 bytes) comes from the Keychain entry `request-state-key` (renamed from `hmac-key`). The binding to tool name + arguments already gives the PRD's binding to operation and `change_id`. Multi-instance HTTP needs the shared key, which `keys=` provides.
- **A bad `requestState` is a protocol error**, not `VALIDATION_ERROR`. Scenarios 15 and 19 assert "rejected, no change".
- **The confirmation resolver owns the prechecks** in this order: ownership, lifecycle status and idempotency, rate limit, capability. Only then does it return `Elicit`.

Found problems that M1 must handle:

- **Unknown top-level arguments are silently ignored** by the SDK (a tool called with an extra `customer_id` succeeds). Nested models with `extra="forbid"` are rejected. The PRD requires rejection, so M1 adds a check that compares the call's arguments with the tool's declared parameters and returns `VALIDATION_ERROR`.
- **Schema-level validation errors come back as text** ("Error executing tool propose: 1 validation error ... changes.0.name Extra inputs are not permitted") without a structured code. M1 decides between accepting this for schema errors (field and reason are in the text) and validating the payload in the tool body to return `VALIDATION_ERROR` with `field`.

Not verified in M0 (needs a human at a real client):

- Which protocol version Claude Code CLI, the VS Code extension and MCP Inspector negotiate, and whether each shows the form. This picks the demo client.
- Bearer middleware in front of stateless Streamable HTTP (moves to M4).

## D3. Validation inside the tool body, plus an argument guard (M1)

- Tool parameters that need business validation (domain, record type) are typed as `str` in the signature and validated in the body, so a bad value returns `VALIDATION_ERROR` with `field` instead of the SDK's text-only error. The JSON Schema still lists allowed values (`enum` via `json_schema_extra`) for the model.
- Every tool runs through `tools/runner.py`, which compares the raw call arguments with the tool's allowed names and rejects anything else with `VALIDATION_ERROR` (fixes the D2 finding that the SDK drops unknown top-level arguments). A smuggled `customer_id` is rejected, not ignored.
- Nested Pydantic models (M2 operations) keep `extra="forbid"`; their schema errors may still come back as SDK text. Decide in M2 whether to validate the `changes` payload in the body as well.

## D4. Write flow on SDK 2.3 (M2)

- **Resolver union must name the member classes.** The tool parameter is `Annotated[AcceptedElicitation[Confirm] | DeclinedElicitation | CancelledElicitation | Blocked | Replayed, Resolve(...)]`. Written as `ElicitationResult[Confirm] | ...`, the SDK does not recognise the outcome opt-in, passes only the unwrapped `Confirm` and aborts the call on decline, so the decline would never reach the audit.
- **A resolver value that is not `Elicit(...)` arrives wrapped** as `AcceptedElicitation(data=<value>)`. The tool body unwraps `Blocked` and `Replayed` before anything else. Client answers are validated against the `Confirm` schema, so a client cannot forge a `Blocked` or `Replayed`.
- **No `from __future__ import annotations` in `tools/changes.py`**: `Resolve(...)` points at closures, so annotations must be evaluated when the tool is defined.
- **Confirmation outcomes** stored in the audit: `approved`, `declined`, `cancelled`, `not_confirmed` (accept with `confirm: false`).
- **Diff records carry no `record_id`.** The ID sits on the diff entry (null for a create until it is applied), the record has `name`, `type`, `value`, `ttl`, `priority`.
- **Validation runs in the tool body** for `changes` too (D3): the parameter is typed `list[dict]` with the full operation schema inlined via `json_schema_extra`, and `domain/operations.py` maps Pydantic errors to `VALIDATION_ERROR` with a `changes[i].field` path.
- **Multicast addresses** pass `ipaddress.is_global` for some ranges (e.g. `224.0.0.1`), so `is_multicast` is checked as well.
- **Headless `claude -p` cancels every elicitation** (2026-12-01, observed: `confirmation_outcome = cancelled`). The server fails closed, so nothing changes, but the demo needs an interactive Claude Code session.
- **Claude Code desktop app (Code tab) declines elicitation without showing a dialog** (2026-12-01, observed: `confirmation_outcome = declined` about 5 s after the proposal, user saw no dialog). Same fail-closed result. The demo uses the Claude Code CLI in a terminal unless that also fails.

## D5. Accept approves: `confirm` defaults to true

The first form had `confirm` defaulting to false, so approving needed two actions: tick the field, then accept. In the Claude Code CLI a real user pressed accept twice and both changes were refused (`not_confirmed`). The field now defaults to true: accept approves, declining or cancelling refuses. An unticked field also refuses, but whether a client lets the user untick it is not guaranteed (in the Claude Code CLI, Enter submits it ticked), so the form tells the user to decline or cancel to refuse. The protection is unchanged: the dialog is shown by the client, its text is built by the server, and the model cannot answer it. An accept without content also approves, since the default applies.

## D6. Error text repeats the structured details

Some clients pass only the text part of a tool result to the model. The text of an error result now carries `field`, `retry_after_s` and `current_status` too, e.g. `VALIDATION_ERROR (field: changes[0].value): ...`, and hints no longer point at structured keys the model may not see. Found in a Claude Code CLI run on 2026-12-01.

## D7. Audit and limits as one outermost middleware (M3)

- `audit.AuditMiddleware` wraps every `tools/call` and `resources/read`: one JSON line on stderr (customer, tool, bounded arguments, result code, `change_id`, round, duration) and the 60-calls-a-minute limit. It is inserted at the front of `MCPServer.middleware`, ahead of the SDK's `requestState` check, so a forged state is logged (`PROTOCOL_ERROR`) and counted too. The SDK marks the middleware list as subject to change in 2.x minors; a test covers the forged-state log line.
- The write limit (20 an hour) lives in `ChangeService`: checked before the dialog and again inside the write transaction, counted only after a write. Idempotent replays do not count. Counters are fixed windows in SQLite.
- Static resources get no `Context` in SDK 2.3, so the middleware binds the customer to a context variable that `audit://changes` reads; without it the resource fails closed.
- `httpx` request logging is set to WARNING, so stderr carries only the audit lines.

## D8. HTTP and delivery (M4)

- **Own Bearer check instead of the SDK's OAuth plumbing.** The SDK's `token_verifier` expects OAuth resource metadata; static tokens (PRD 8) are checked by a small ASGI middleware (`http.py`) that answers 401 before the MCP layer and puts the customer on the request scope. `RequestIdentity` reads it for tools and for the `requestState` principal binding.
- **Stateless Streamable HTTP with JSON responses.** No server-side sessions, so a legacy client's mid-call `elicitation/create` is impossible: those clients get `CONFIRMATION_UNAVAILABLE`. Clients on 2026-07-28 confirm through MRTR as on stdio.
- **Host header allowlist** (local hosts, with and without a port) for DNS rebinding protection, also when the container binds 0.0.0.0. The compose file publishes the port on 127.0.0.1 only.
- **No Keychain in containers.** `KeychainStore.get` returns nothing when no keyring backend exists, so the key falls back to `DOMAIN_OPS_REQUEST_STATE_KEY`. HTTP tokens are made with `tokens create --print-only` inside the container.
- **gitleaks in CI runs from its container image pinned by digest**, not from `gitleaks-action`, which needs a licence key for organisation accounts.
- **The image installs the project with `uv sync --no-editable`.** The default editable install points at `/app/src`, which the runtime stage does not copy; the first build failed with `ModuleNotFoundError: domain_ops`.
- **Compose does not require the key to be set** (`${DOMAIN_OPS_REQUEST_STATE_KEY:-}`), so `docker compose down/exec` work without the script. Without the key the server refuses to start (`No request-state key ... Server not started`, exit 2), checked on 2026-12-01.
