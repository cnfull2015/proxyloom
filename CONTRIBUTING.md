# Contributing to ProxyLoom

Thanks for helping improve ProxyLoom. The project favors a small, auditable, standard-library-first core, a single shared tool layer, and thin MCP/CLI/SDK adapters.

## Development setup

Requires Python 3.11+ and Git.

```bash
git clone https://github.com/cnfull2015/proxyloom.git
cd proxyloom
python -m venv .venv
# Activate the venv for your shell, then:
python -m pip install -U pip
python -m pip install -e ".[mitm]"
python -m unittest discover -s tests -v
```

If you only change HTTP/CONNECT or tool-layer logic, tests still run without `cryptography`; HTTPS tests skip with an explicit reason.

## Architecture rules

- **One tool layer, thin entrances.** Business logic lives in `operations.py` + `session.py` + `tool_specs.py`. MCP (`mcp.py`), one-shot CLI (`cli.py`), and SDK (`workspace.py`) adapt the same `OperationService` tools. Do not add direct proxy logic to an entrance.
- **Long-running state lives in `proxyloom serve`.** CLI commands (except `serve`, lifecycle helpers, `version`, `help`) should remain stateless one-shot calls over `ServiceClient`/HTTP. MCP forwards tool calls to the service; it does not own engines.
- **Extend the contract.** Add a `ToolSpec` with JSON Schema and a `_tool_<name>` handler, then it is automatically available through `/v1/tools`, MCP `tools/list`/`tools/call`, CLI `tools list`/`tools call`, and SDK `Workspace.call_tool`. Add dedicated CLI/SDK sugar only when it improves usability.
- **Keep v1 compatibility.** `server.py`, `control.py`, `daemon.py`, and `client.py` contain the legacy v1 daemon/control API used by `Proxy`/`ProxyClient` and `proxyloom run`. Don't break them casually; new work targets the v2 service and `Workspace`.
- **No third-party dependencies in the base package.** HTTPS interception is the only optional extra (`mitm` → `cryptography`). The MCP stdio implementation is intentionally dependency-free.
- **Python 3.11 compatibility.** Avoid syntax/stdlib APIs added after 3.11 unless guarded.
- **Loopback and token security stay on.** No auto-install CA/trust, no token in CLI args/output/logs, API always loopback-only. Never log or commit real tokens, `.env`, captures, or keys.
- **JSON contracts are public.** If you change Flow wire fields, Tool schemas, HTTP API envelopes, CLI JSON, or exit codes, update `docs/control-api.md`, `skills/proxyloom/references/`, tests, and `CHANGELOG.md`.
- **Synthetic tests only.** Never add real captured credentials or private traffic. Use local synthetic servers and free ports (`0`).

## Code layout

- `src/proxyloom/proxy.py` — asyncio proxy engine, CONNECT/MITM, replay execution.
- `src/proxyloom/httpio.py` — strict HTTP/1.x readers.
- `src/proxyloom/session.py` — embedded `ProxySession` (engine thread, queue, info).
- `src/proxyloom/operations.py` — common tool/service layer and offline capture loading.
- `src/proxyloom/tool_specs.py` — shared JSON Schemas, MCP tool definitions, validation, `ToolError`.
- `src/proxyloom/service_server.py`, `service_runtime.py` — Tool HTTP API service and detached start/stop helpers.
- `src/proxyloom/service_client.py` — config discovery + thin HTTP client used by CLI/MCP/SDK.
- `src/proxyloom/mcp.py` — dependency-free MCP stdio adapter.
- `src/proxyloom/cli.py` — service lifecycle, one-shot tool commands, MCP command, legacy `run`.
- `src/proxyloom/workspace.py` — primary Python SDK; `client.py` — legacy v1 SDK classes.
- `src/proxyloom/ca.py`, `models.py`, `store.py`, `export.py`, `util.py` — supporting core.
- `skills/`, `docs/`, `examples/` — integration and agent documentation.

## Pull requests

1. Open an issue/discussion for larger behavioral/API changes.
2. Keep changes focused; include tests for new behavior and failure paths.
3. Run:
   ```bash
   python -m compileall -q src tests examples
python -m pyflakes src/proxyloom tests examples     # optional; excludes vendored official SunnyNet sources
   python -m unittest discover -s tests -v
   ```
4. Update docs, skill references, and `CHANGELOG.md` under an `Unreleased` heading when appropriate.
5. Describe problem, approach, test evidence, and security/tradeoffs.

## Commit style

Conventional prefixes welcome but not mandatory: `feat:`, `fix:`, `docs:`, `test:`, `chore:`, `ci:`. Keep commits reviewable; never commit runtime state, exports, `.deps/`, `.test-tmp/`, `.env`, tokens, or keys.
