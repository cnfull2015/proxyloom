# ProxyLoom Skills

Portable Agent Skills for ProxyLoom v2. Each skill folder has a `SKILL.md` (YAML frontmatter + instructions) and self-contained `references/`.

## Available skills

| Skill | Use it for |
| --- | --- |
| [`proxyloom`](proxyloom/SKILL.md) | Capture, inspect, wait for, replay, and export local HTTP/HTTPS traffic via MCP tools or stateless one-shot CLI commands. |

## Install

1. Install ProxyLoom in the environment your agent shell uses and start the local service:
   ```bash
   python -m pip install "proxyloom[mitm]"        # or: python -m pip install -e ".[mitm]" in a checkout
   proxyloom serve                               # long-lived; default API 127.0.0.1:18788, proxy 127.0.0.1:8080
   ```
   Agents that use MCP can configure `proxyloom mcp` as a stdio server instead of (or in addition to) the CLI. The service must be running for tool calls.
2. Copy or import the entire `proxyloom/` folder into the skills directory that your agent scans. Exact discovery paths vary by client/version; common conventions include `~/.agents/skills/` and client-specific `skills/` folders. Check the client's documentation or Skills UI.
3. Refresh the agent's skill list and ask it to use `proxyloom` for a concrete debugging task.

Keep `references/` beside `SKILL.md`; the skill's CLI/SDK/workflow guidance is self-contained.

## Client notes

- **Codex / generic Agent Skills clients**: copy the folder to the configured skills location and refresh. The skill uses shell commands plus optional MCP tools and is model-agnostic.
- **WorkBuddy**: import the folder via the client's skill management UI or copy it into its local skill directory. Same `SKILL.md`; no WorkBuddy-only API required.
- **DeepSeek Harness (DSH)**: make the folder discoverable through the skill directories configured for your DSH profile/session, or add it via your normal skill import mechanism. Paths vary by profile and version; check the skill list after refreshing. DSH can use the CLI fallback even if MCP is not configured for the session.
- **MCP hosts**: run `proxyloom mcp` as a stdio MCP server (after `proxyloom serve`), then use the 25 tools directly (11 original + 14 Sunny Full tools). The same instructions in `SKILL.md` apply.

## Safety

The skill tells the agent to intercept only authorized traffic, ask before enabling HTTPS decryption or changing trust, keep tokens and `service.json` private, manage sessions responsibly, and stop daemons it starts. Review `skills/proxyloom/SKILL.md` before deploying it in a shared environment.
