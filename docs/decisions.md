# Design decisions

Short records of decisions and their reasons. Newest last.

## D1. Zone version per zone, not per record

Any applied change or rollback invalidates every open proposal for the zone (`ZONE_CHANGED`). Simpler to implement and reason about than per-record versions, and stricter: a proposal is never applied to a zone the human did not see.

## D2. M0 spike results (mcp SDK 2.3.0, 2026-12-01)

Spike code: `spikes/` (throwaway). Run with `uv run pytest spikes -q`. All 21 spike tests pass.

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
