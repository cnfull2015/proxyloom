# Contributing to ProxyLoom

Thanks for helping improve ProxyLoom. The project favors a small, auditable, standard-library-first core and clear boundaries for agents and applications.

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

If you only change HTTP/CONNECT functionality, the tests still run without `cryptography`; HTTPS tests are skipped with an explicit reason.

## What to keep in mind

- **No third-party dependencies in the base package.** HTTPS interception is the only optional extra (`mitm` → `cryptography`). Discuss new dependencies in an issue first.
- **Python 3.11 compatibility.** Avoid syntax/stdlib APIs added after 3.11 unless guarded.
- **Loopback and token security stay on.** Do not expose the control API broadly, log tokens, or auto-install the CA into trust stores.
- **Structured JSON is a public contract.** If you change `Flow` wire fields, CLI JSON, or control API shapes, update `docs/control-api.md`, `skills/proxyloom/references/`, tests, and `CHANGELOG.md`.
- **Tests use synthetic data.** Never add real captured credentials or private traffic to fixtures. Prefer local in-process upstream servers and free ports (`0`).
- **Scope honesty.** v1.0 does not support WebSocket upgrades, HTTP/2, process-targeted capture, or transparent interception. Don't silently broaden claims in docs.

## Code layout

- `src/proxyloom/proxy.py` — asyncio proxy engine, CONNECT/MITM, replay.
- `src/proxyloom/httpio.py` — strict HTTP/1.x message readers.
- `src/proxyloom/models.py` / `store.py` — Flow wire model and bounded store.
- `src/proxyloom/control.py` / `server.py` / `daemon.py` — control plane and lifecycle.
- `src/proxyloom/client.py` / `cli.py` — Python SDK and CLI.
- `src/proxyloom/ca.py` — opt-in CA; only imported lazily for HTTPS.
- `skills/`, `docs/`, `examples/` — integration and agent documentation.

## Pull requests

1. Open an issue or discussion for larger behavioral/API changes before implementing.
2. Keep changes focused; include tests for new behavior and failure paths.
3. Run:
   ```bash
   python -m compileall -q src tests examples
   python -m unittest discover -s tests -v
   ```
4. Update documentation and `CHANGELOG.md` under an `Unreleased` heading when appropriate.
5. Describe the problem, approach, test evidence, and any security/behavior tradeoffs in the PR.

## Commit style

Conventional prefixes are welcome but not mandatory: `feat:`, `fix:`, `docs:`, `test:`, `chore:`, `ci:`. Keep commits reviewable and avoid committing runtime state, exports, `.deps/`, `.test-tmp/`, or keys.
