# Vendored SunnyNet Full SDK

This directory contains the official **SunnyNet Full SDK v1.5.2** Python wrapper and native library, vendored by ProxyLoom for full protocol/event/API integration.

- Upstream repository: <https://github.com/qtgolang/SunnyNet>
- Upstream release: <https://github.com/qtgolang/SunnyNet/releases/tag/v1.5.2> (published 2026-12-02)
- Assets used:
  - `5.Python.7z` → `Python/SunnyNet/*` and `Python/SunnyNet64.dll`
  - `1.Full.SDK.7z` → checked that its `[Full]SDK/windows/SunnyNet64.dll` matches the vendored DLL hash; the Full archive also contains Windows x86, Linux and Android native libraries/headers that are not redistributed in this release
- Official license: MIT, Copyright (c) 2025 秦天 (see `LICENSE`)
- `SunnyNet64.dll` SHA-256: `C3F5FEB36271FEE2E9DF4B5CBCEA6F591CA946DC03D36B907DE030B113009095` (42,759,680 bytes, official v1.5.2 Python archive; reports engine version `V2026-12-02`)

## Local modifications (compatibility only)

The Python API is otherwise unmodified. Three small fixes make the official wrapper usable as an installed library:

1. `SunnyDLL.py`: locate the native library relative to this package directory (or via `PROXYLOOM_SUNNY_LIBRARY` / `SUNNYNET_LIBRARY`) instead of only `./SunnyNet64.dll`; raise `ImportError` with a useful message instead of printing a message and calling `exit(1)` when the native library cannot be loaded. Added macOS/Linux candidate names for Full SDK builds.
2. `Event.py`: `Response.get_all_header()` calls the exported `GetResponseAllHeader` symbol with a fallback to the historic `GetAllHeader` name (the official v1.5.2 DLL exports the former; the unmodified wrapper raised `AttributeError`).
3. `HTTPClient.py`: `SunnyHTTPClient.get_error()` returns `""` when the DLL does not export `HTTPClientGetErr` (the official v1.5.2 Python wrapper references that symbol, but the Full DLL has no such export).

The official upstream copyright and license notice remain in effect for everything in this directory. ProxyLoom's integration code lives in `proxyloom.sunny_backend` and does not claim authorship of SunnyNet.

## Security and usage notes

SunnyNet Full is a native network interception engine that can:
- install certificates into the system trust store (only when explicitly requested via `install_cert`),
- modify system proxy settings (only via explicit `set_ie_proxy` or generic API calls),
- load kernel/network drivers/TUN capture (only when explicitly requested via process/driver options),
- execute scripts via the Full script engine.

Only use it on systems and traffic you are authorized to inspect. Full SDK replaces Mini because script editing and every official capability are required; the Mini asset is not used.
