# 发布流程

项目遵循语义化版本与 Git tag。`v1.0.0` 是旧的守护式 CLI/SDK；**v2.0.0** 引入服务 + 一次性 CLI + 通用工具层 + MCP + Workspace SDK；**v2.1.0** 加入官方 SunnyNet Full v1.5.2 原生后端与零依赖 Node.js SDK。版本号单一来源：`src/proxyloom/_version.py`；`pyproject.toml`、`sdk/nodejs/package.json` 的版本必须一致。

## 发布前检查

1. 工作区干净：`git status --short`。
2. 版本一致：`_version.py`、`pyproject.toml`、`CHANGELOG.md` 的当前章节、README 徽章。`tests/test_packaging.py` 校验前两者与 CHANGELOG。
3. 运行测试与静态检查：

   ```bash
   python -m pip install -e ".[mitm]"
   python -m compileall -q src tests examples
python -m pyflakes src/proxyloom tests examples     # optional; excludes vendored official SunnyNet sources
   python -m unittest discover -s tests -v
   ```

4. 打包测试前确认 skills/docs/tests/examples 都进入源码包（见 `MANIFEST.in`）。
5. 从干净虚拟环境安装 wheel，至少验证：`proxyloom --version`、`proxyloom --json start --api-port 0 --proxy-port 0`、一次 `proxy list`、`flows list --json`、`mcp` 初始化、`stop`。

## 构建产物

```bash
python -m pip install build
python -m build
```

产物：`dist/proxyloom-<version>-py3-none-any.whl`、`dist/proxyloom-<version>.tar.gz`，以及 Node.js SDK 的 `dist/proxyloom-<version>.tgz`。基础安装零第三方 Python 依赖；HTTPS 正文拦截按需安装 `proxyloom[mitm]`。v2.1 wheel 内含 `SunnyNet/`（Windows x64 Full v1.5.2 DLL、官方 Python 包装、LICENSE、vendor 说明）；Node SDK 作为独立 tgz/仓库目录分发，不进入 Python wheel；skills/docs/examples/tests 在源码包和仓库中。

在受限环境无法使用 `python -m build` 时，可直接调用 setuptools 的 `bdist_wheel`/`sdist --dist-dir dist`（等价产物），然后解包检查 METADATA、Requires-Python、入口点及源码包内容。

> Windows 本地构建 wheel 时，对 42 MB 的 SunnyNet Full DLL 使用默认 deflate 可能非常慢；可用 `python -c "import setuptools; setuptools.setup()" bdist_wheel --compression=stored --dist-dir dist` 生成未压缩 DLL 的 wheel（约 43 MB，安装/上传仍可接受）。sdist 仍按标准 gzip 压缩。Node SDK 目录可用 `tar -czf dist/proxyloom-<version>.tgz` 按 npm `package/` 结构打包。

## GitHub 发布

```bash
git tag -a v2.1.0 -m "ProxyLoom 2.1.0"
git push origin main
git push origin v2.1.0
gh release create v2.1.0 dist/proxyloom-2.1.0-py3-none-any.whl dist/proxyloom-2.1.0.tar.gz dist/proxyloom-2.1.0.tgz \
  --title "ProxyLoom v2.1.0" --notes-file release-notes.md --latest
```

- `v1.0.0` tag/release 保持不变。
- 目前只发布 GitHub Release，不自动发布到 PyPI。将来若发布 PyPI，使用 Trusted Publishing 或受限 token，并在干净环境重新验证 `pip install proxyloom[mitm]`。
- 发布后检查 GitHub Actions 6 个矩阵任务（Ubuntu/Windows × Python 3.11/3.12/3.13）全部通过（CI 通过 `actions/setup-node@v4` 安装 Node 20 运行 Node SDK 集成测试），README 徽章/链接可达。若 `actions/checkout`、`actions/setup-python` 或 `actions/setup-node` 出现 Node 运行时弃用提示，可在单独维护提交中升级 action 主版本并重新跑 CI（不要移动已发布的版本 tag）。
