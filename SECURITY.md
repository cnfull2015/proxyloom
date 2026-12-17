# Security Policy

ProxyLoom handles intercepted traffic and, when HTTPS interception is enabled, private keys. Please treat security and privacy issues seriously.

## Supported versions

| Version | Supported |
| --- | --- |
| 1.0.x | Yes |
| < 1.0 | No |

## Reporting a vulnerability

Do **not** open a public issue containing captured traffic, bearer tokens, CA private keys, or step-by-step abuse details.

Use GitHub's private vulnerability reporting for `cnfull2015/proxyloom` if it is enabled for the repository. If it is not available, open a minimal public issue asking the maintainer to establish a private channel; do not include sensitive details. Expect acknowledgement within a reasonable best-effort timeframe; this is a community project without a paid incident-response team.

Useful reports include: affected version/commit, operating system/Python version, minimal synthetic reproduction, security impact, and suggested fix.

## Security model and reminders

- Proxy port: loopback by default; can be changed with `--host`. Binding to a non-loopback address creates an open proxy and is the operator's responsibility.
- Control API: always bound to `127.0.0.1`, protected by a per-daemon random bearer token in `<home>/server.json`. Any local process that can read that file can already read captured traffic. OS account isolation is the boundary.
- State directory: contains full request/response data, the control token, and (with `--https`) CA/leaf private keys. Keep it private and out of version control/shared storage.
- CA: ProxyLoom never installs its CA into trust stores. Users must explicitly trust the generated CA only in test clients/environments and remove trust when finished.
- Upstream TLS verification is on by default. `--insecure-upstream` disables it and must only be used in authorized local testing.
- Captured content can include credentials, personal data, and proprietary information. Only inspect traffic you are authorized to inspect.
- The loopback control API is not designed as a public/multi-tenant API: there is no HTTPS, CORS support, rate limiting, or role system.

## Dependency notes

The base package has no third-party runtime dependencies. The optional `mitm` extra uses `cryptography`. Report vulnerabilities in that dependency upstream as appropriate, and update the minimum version in `pyproject.toml` if needed.
