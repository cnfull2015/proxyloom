# ProxyLoom Skills

This directory contains portable Agent Skills for ProxyLoom. Each skill is a folder with a `SKILL.md` (YAML frontmatter + instructions) and self-contained `references/`.

## Available skills

| Skill | Use it for |
| --- | --- |
| [`proxyloom`](proxyloom/SKILL.md) | Capture, inspect, wait for, replay, and export local HTTP/HTTPS traffic using the `proxyloom` CLI/SDK. |

## Install

1. Install ProxyLoom in the environment your agent shell uses:
   ```bash
   python -m pip install "proxyloom[mitm]"
   # or, in a source checkout: python -m pip install -e ".[mitm]"
   proxyloom --version
   ```
2. Copy or import the entire `proxyloom/` folder into the skills directory that your agent scans. The exact discovery path differs by client/version; common conventions include `~/.agents/skills/` and app-specific `skills/` folders. Check the client's documentation or UI for its Skills/Extensions directory.
3. Restart or refresh the agent's skill list, then ask it to use the `proxyloom` skill with a concrete debugging task.

Do not copy only `SKILL.md`; keep `references/` beside it so the agent can read CLI/SDK details offline.

## Client notes

- **Codex / generic Agent Skills clients**: copy the folder to the configured skills location and refresh. The skill only uses shell commands and Python, so it is model-agnostic.
- **WorkBuddy**: import the folder through the client's skill management UI or copy it into its local skill directory. Use the same `SKILL.md`; no WorkBuddy-only API is required.
- **DeepSeek Harness (DSH)**: make the folder discoverable through the skill directories configured for your DSH profile/session, or add its instructions to the session through your normal skill import mechanism. Paths vary with profile and installation; check the skill list after refreshing.
- **Other agents**: any runtime that supports `SKILL.md` folders or can be instructed to read a local instruction file can use it directly.

## Safety

The skill tells the agent to intercept only authorized traffic, ask before enabling HTTPS decryption or changing trust, keep the control token private, and stop daemons it starts. Review `skills/proxyloom/SKILL.md` before deploying it in a shared environment.
