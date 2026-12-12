# hermes-opencode: design

## What
A standalone Hermes plugin that adds one tool, `code_mode({code})`. The model writes one short script in
**psychoscript** (npm `psychoscript` 0.3.x, MIT, Node >= 24), opencode's confined cut-down JavaScript interpreter.
The script runs in a Node sidecar owned by the plugin. It has no network, file, process or timer access. Hermes tool
calls are its only way out. Tool permissions still apply inside the script.

## Boundaries
- Node, psychoscript, discovery and limits live in the plugin. Nothing of them lives in Hermes core.
- No overlap with the Python `execute_code` allow-list work in Hermes.

## The permission problem (why a seam is needed)
The plugin `dispatch_tool` helper uses registry dispatch, and `execute_code` RPC uses a lower-level dispatcher.
Neither runs the full turn executor. Nested calls get hosted refusal and `pre_tool_call` blocks. They do not get
per-turn guardrails, native terminal approval preparation, or inline executors. Those live on the agent object, which
the RPC callback does not have.

The required seam is a small, host-owned, turn-scoped API, `ctx.nested_dispatch(name, args)`, that runs a nested call
through the same executor as a direct call. Parity means: denied directly if and only if denied nested; approved
directly if and only if approved nested.

Hermes PRs that touch nested calls but are not this seam: one restores nested `post_tool_call` hooks, another lets
plugins register Python paths for `execute_code`. No upstream change provides turn-executor nested dispatch.

## v1 decisions
1. No durable nested-effect records. If a script crashes or times out, a nested call it already started may or may not
   have run. This is documented in the README and the tool description, and the error names the last nested call
   started.
2. Stock-Hermes compatible via feature detection. The plugin probes `ctx.nested_dispatch` at registration:
   - present: register `code_mode`;
   - absent: register nothing, spawn nothing, log exactly one line, and never fall back to `dispatch_tool` or registry
     dispatch, because that would silently drop guardrails and approvals.

## Components
- `hermes_opencode/__init__.py`: `register(ctx)`, seam probe, tool schema.
- `hermes_opencode/bridge.py`: stdio JSON-lines bridge. Each guest call is forwarded through the host seam. Limits:
  50 calls, 30 s wall time, 256 KB output.
- `sidecar/run.mjs`: reads a script, exposes `hermes.call(name, args)`, writes requests and reads results over stdio.

## Acceptance
- Stock Hermes: install and CI green, `code_mode` not registered, one log line, zero Node processes spawned.
- A Hermes with the seam: at least 10 tool calls in one `code_mode` call in a real turn; direct and nested parity for
  deny and allow-once; a denied call inside the script stays denied; confinement; a token benchmark against plain tool
  calls.

## Later
- Durable nested-effect records (start-record before dispatch, settle after).
- `hermes.search(query)` typed tool discovery.
- Upstreaming the turn-executor seam to Hermes.
