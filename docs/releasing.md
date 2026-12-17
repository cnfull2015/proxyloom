# 发布流程

项目遵循语义化版本与 Git tag。`v1.0.0` 是旧的守护式 CLI/SDK；**v2.0.0** 引入服务 + 一次性 CLI + 通用工具层 + MCP + Workspace SDK，是一次架构主版本升级。版本号单一来源：`src/proxyloom/_version.py`；`pyproject.toml` 的版本必须一致。

## 发布前检查

1. 工作区干净：`git status --short`。
2. 版本一致：`_version.py`、`pyproject.toml`、`CHANGELOG.md` 的当前章节、README 徽章。`tests/test_packaging.py` 校验前两者与 CHANGELOG。
3. 运行测试与静态检查：

   ```bash
   python -m pip install -e ".[mitm]"
   python -m compileall -q src tests examples
   python -m pyflakes src tests examples     # optional, install pyflakes
   python -m unittest discover -s tests -v
   ```

4. 打包测试前确认 skills/docs/tests/examples 都进入源码包（见 `MANIFEST.in`）。
5. 从干净虚拟环境安装 wheel，至少验证：`proxyloom --version`、`proxyloom --json start --api-port 0 --proxy-port 0`、一次 `proxy list`、`flows list --json`、`mcp` 初始化、`stop`。

## 构建产物

```bash
python -m pip install build
python -m build
```

产物：`dist/proxyloom-<version>-py3-none-any.whl` 与 `dist/proxyloom-<version>.tar.gz`。基础安装零第三方依赖；HTTPS 正文拦截按需安装 `proxyloom[mitm]`。wheel 仅含 Python 包；skills/docs/examples/tests 在源码包和仓库中。

在受限环境无法使用 `python -m build` 时，可直接调用 setuptools 的 `bdist_wheel`/`sdist --dist-dir dist`（等价产物），然后解包检查 METADATA、Requires-Python、入口点及源码包内容。

## GitHub 发布

```bash
git tag -a v2.0.0 -m "ProxyLoom 2.0.0"
git push origin main
git push origin v2.0.0
gh release create v2.0.0 dist/proxyloom-2.0.0-py3-none-any.whl dist/proxyloom-2.0.0.tar.gz \
  --title "ProxyLoom v2.0.0" --notes-file release-notes.md --latest
```

- `v1.0.0` tag/release 保持不变。
- 目前只发布 GitHub Release，不自动发布到 PyPI。将来若发布 PyPI，使用 Trusted Publishing 或受限 token，并在干净环境重新验证 `pip install proxyloom[mitm]`。
- 发布后检查 GitHub Actions 6 个矩阵任务（Ubuntu/Windows × Python 3.11/3.12/3.13）全部通过，README 徽章/链接可达。若 `actions/checkout` 或 `actions/setup-python` 出现 Node 运行时弃用提示，可在单独维护提交中升级 action 主版本并重新跑 CI（不要移动已发布的版本 tag）。
