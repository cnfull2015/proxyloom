# 发布流程

本项目使用语义化版本与 Git tag。当前版本为 `1.0.0`，版本号单一来源是 `src/proxyloom/_version.py`，`pyproject.toml` 中的版本必须一致。

## 发布前检查

1. 确保工作区干净：`git status --short`。
2. 确认版本号：
   - `src/proxyloom/_version.py` 的 `__version__`
   - `pyproject.toml` 的 `[project].version`
   - `CHANGELOG.md` 的对应章节与日期
   - `tests/test_packaging.py` 会自动校验前两者一致。
3. 运行测试：

   ```bash
   python -m pip install -e ".[mitm]"
   python -m compileall -q src tests examples
   python -m unittest discover -s tests -v
   ```

4. 检查文档链接和 `skills/` 引用是否仍有效（`tests/test_packaging.py` 包含基本检查）。

## 构建产物

```bash
python -m pip install build
python -m build
```

会生成：

- `dist/proxyloom-<version>-py3-none-any.whl`（纯 Python，所有平台可用；HTTPS 功能按需安装 `cryptography`）
- `dist/proxyloom-<version>.tar.gz`

基础安装不需要第三方依赖；完整安装 `pip install "proxyloom[mitm]"`。若要验证 wheel 内容，可查看其中的 `proxyloom/py.typed`、`METADATA` 与 entry points。

## 发布到 GitHub

```bash
git tag -a v1.0.0 -m "ProxyLoom 1.0.0"
git push origin main
git push origin v1.0.0
gh release create v1.0.0 dist/proxyloom-1.0.0-py3-none-any.whl dist/proxyloom-1.0.0.tar.gz \
  --title "v1.0.0" --notes-file <release-notes.md>
```

`v1.0.0` 目前只发布 GitHub Release（含 wheel/sdist），未自动发布到 PyPI。若将来发布到 PyPI，应配置 Trusted Publishing 或受限 API Token，并重新验证 `pip install proxyloom[mitm]`；不要把密钥提交到仓库。

## 发布后验证

- 从 GitHub Release 下载 wheel，在干净虚拟环境 `pip install proxyloom-1.0.0-py3-none-any.whl`，运行 `proxyloom --version` 与基本 HTTP 抓包。
- 确认 `main` 的 CI 全部通过。
- 确认 README 中的 Release/CI 徽章与链接可达。
