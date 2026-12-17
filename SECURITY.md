# Security Policy

ProxyLoom handles intercepted traffic and, when HTTPS interception is enabled, private keys. Treat security and privacy issues seriously.

## Supported versions

| Version | Supported |
| --- | --- |
| 2.1.x | Yes |
| 2.0.x | Best effort; upgrade to 2.1 for the bundled SunnyNet Full backend and its native-library updates |
| 1.0.x | Legacy; security fixes only on a best-effort basis |
| < 1.0 | No |

## Reporting a vulnerability

Do **not** open a public issue containing captured traffic, bearer tokens, CA private keys, `.env` secrets, or abuse details.

Use GitHub private vulnerability reporting for `cnfull2015/proxyloom` if enabled. If not available, open a minimal public issue asking the maintainer to establish a private channel; do not include sensitive details. Useful reports include affected version/commit, OS/Python version, minimal synthetic reproduction, impact, and suggested fix.

## v2 security model

- **Service API**: `proxyloom serve` always binds its Tool HTTP API to `127.0.0.1` (default port 18788). Every endpoint except `/health` requires `Authorization: Bearer <token>`; comparison uses constant-time HMAC comparison. There is no TLS, CORS, rate limiting, role model, or multi-tenant isolation — this is a single-user local debugging service.
- **Token**: taken from process env/.env `PROXYLOOM_TOKEN`, else reused/generated and written to `<home>/token` (mode 0600) and `<home>/service.json` (0600). Token is never included in CLI JSON output or logs. The CLI intentionally has no `--token` flag so secrets do not appear in process lists or shell history; set env/.env for CLI/MCP or pass `token=` explicitly in the Python SDK.
- **State directory** (`<home>`, default `~/.proxyloom`): contains `service.json`, `token`, `proxyloom-service.log`, proxy session journals (`sessions/<id>/flows.ndjson`), Sunny session journals (`sessions/ss_<id>/sunny_events.ndjson`), and with HTTPS `ca/ca.key.pem`, `ca/leaf.key.pem`, cached host certificates. Anyone able to read it can control the service and read captured or pre-existing local files via export paths. Keep it private and outside version control/shared storage.
- **MCP adapter**: `proxyloom mcp` is a stdio-only process; it does not listen on a port and forwards tool calls to the local service using the same config. stdout is reserved for MCP messages; errors for tool calls are returned to the host. Do not put tokens in MCP command arguments; use env/.env.
- **One-shot CLI**: stateless per invocation; each command sends one request to the service and prints a result. It still trusts env/.env/service.json for credentials. Tokens and `.env` files are never printed. Offline file paths passed to the service are resolved on the service host; CLI resolves relative local paths first.
- **Proxy sessions**: default bind `127.0.0.1`; `proxy_start`/`proxy start --host` can bind another address (open proxy risk is the operator's responsibility). HTTP capture stores bodies in base64; truncation flags must be respected.
- **HTTPS CA**: never installed automatically into trust stores. Only enable `--https`/`https=true` with authorization; trust the returned CA only in controlled test clients and remove trust afterwards. `ca.key.pem` and `.env` must never be shared. `--insecure-upstream` disables upstream TLS verification and is for controlled local testing only.
- **Exports**: `flows_export output_path` can write to any path the service process can access. Agents/MCP callers should only export to an explicit task directory; untrusted callers with the token are already fully trusted.
- **SunnyNet Full native backend (v2.1)**: vendored official Full v1.5.2 DLL/Python wrapper under `src/SunnyNet/` is loaded lazily only by `sunny_*` calls (Windows x64 runtime bundled). Sunny events include headers/cookies/bodies and are stored in memory and `sunny_events.ndjson`; anyone with the API token can read them and invoke `sunny_call`, which can perform active sends, load scripts, change proxy/DNS/certificate rules, and open drivers. `sunny_start` options `install_cert`, `set_ie_proxy`, process/PID/all capture, and `driver_mode` (Proxifier/NFAPI/TUN) are privileged opt-ins and are never enabled by default. The Full script engine executes operator-supplied scripts without ProxyLoom sandboxing; use trusted scripts only. The service token model does not add per-tool role restrictions for Sunny calls, so treat the token as full local control. Real driver/TUN/process/UDP capture requires administrator privileges and was not exercised in the non-elevated build environment.

## Dependencies

The base package has no third-party Python runtime dependencies and now bundles the official SunnyNet Full v1.5.2 native DLL/Python wrapper (MIT, copyright 2025 秦天) for Windows x64; see `src/SunnyNet/PROXYLOOM_VENDOR.md` for provenance, SHA-256 and compatibility changes. Report native SunnyNet vulnerabilities upstream at <https://github.com/qtgolang/SunnyNet> and ProxyLoom integration issues here. The optional `mitm` extra uses `cryptography`; report vulnerabilities upstream as appropriate. `cryptography>=42` is the declared minimum. Python >=3.11 is required.

## Privacy

Only intercept traffic you own or are authorized to inspect. Captures may contain credentials, cookies, tokens, and personal data. Clear/delete synthetic or sensitive captures when finished; never commit real captures, service state, `.env` files, or private keys.
