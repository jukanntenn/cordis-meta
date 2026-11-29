# Deployment

[TOC]

## 构建

PyPI 包名 `cordis-meta`（不用 `cordis-py`：它与已占用的 `cordispy` 只差分隔符，会被 PyPI 的相似名校验拒绝），导入名 `cordis`。发布前建议验证产物可用——冒烟检查，以及对打包出的 wheel 跑全量测试：

```bash
# 生成 sdist 和 wheel 到 dist/（已 gitignore；--clear 先清空旧产物）
uv build [--clear]
# 冒烟检查：在隔离环境里安装 wheel 并导入
uv run --isolated --no-project --with dist/*.whl python -c "import cordis"
# 对打包出的 wheel 跑全量测试（-o addopts="" 关掉覆盖率，--with 在隔离环境现装测试工具）
uv run --isolated --no-project --with "dist/*.whl" --with "pytest>=9.2" \
    --with "pytest-asyncio>=1.5" --with "looptime>=0.9" \
    pytest tests -o addopts="" -q -p no:cacheprovider
```

构建后端是 `uv_build`，其版本上限跟 uv 的小版本走，升级 uv 时需同步改 `pyproject.toml` 和工作流里的 `version`。

## 升版本

版本号遵循语义化版本，当前处于 0.x 预发布阶段，用 PEP 440 的 rc 后缀（如 `0.1.0rc1`）：

```bash
# 更新 pyproject.toml 里的版本号并重新锁定 uv.lock（--frozen 可跳过重锁；或用 --bump rc / --bump stable 等自动推导）
uv version 0.1.0rc2
```

发布前把 `CHANGELOG.md` 的 Unreleased 小节改成对应版本号。

## 发布到 TestPyPI

TestPyPI 与正式 PyPI 是两个独立站点：账号、API token、项目互不相通，仅用于演练发布和验证安装。上传入口是 `https://test.pypi.org/legacy/`，索引是 `https://test.pypi.org/simple/`。

先在 test.pypi.org 注册账号，并在账户设置里创建一个只授权本项目的 API token（形如 `pypi-…`），然后：

```bash
# 干跑：校验包元数据，不上传、不需要任何凭证
uv publish --publish-url https://test.pypi.org/legacy/ --dry-run
# 把 token 持久化进 uv 凭证库（username 填 __token__，password 提示里粘贴 token；隐藏输入，不进 shell 历史）
uv auth login https://test.pypi.org/legacy/ --username __token__
# 正式上传：uv publish 自动读取凭证库，不再提示输入（默认上传 dist/ 下所有文件）
uv publish --publish-url https://test.pypi.org/legacy/
# 从 TestPyPI 安装验证
uv run --isolated --no-project \
    --index https://test.pypi.org/simple/ \
    --index-strategy unsafe-best-match \
    --with "cordis-meta==0.1.0rc1" --refresh-package cordis-meta \
    python -c "import cordis"
```

`uv auth login` 把凭证存进 uv 自带的凭证库（路径见 `uv auth dir`，默认 `~/.local/share/uv/credentials/credentials.toml`，明文、文件权限 0600），按 service 隔离，不影响其它站点，之后 `uv publish` 自动读取，无需再传 token；清除凭证用 `uv auth logout https://test.pypi.org/legacy/`。想改用系统原生密钥库（Keychain / Credential Manager / SecretService）可设 `UV_PREVIEW_FEATURES=native-auth`，该功能尚处 preview，Linux 上依赖 D-Bus SecretService。若不想持久化凭证，可退回一次性环境变量 `UV_PUBLISH_TOKEN=pypi-…`。

`--index-strategy unsafe-best-match` 是必需的：uv 默认只在第一个含有某包的索引里解析它的版本，TestPyPI 上的同名占位包会把依赖解析卡死；改用该策略后，`cordis-meta` 取自 TestPyPI，其依赖回落到正式 PyPI。上传成功过的文件名不可重发，再次演练请换新的版本号。

## 发布到正式 PyPI

首次发布前的一次性配置：

1. 仓库 Settings → Environments 创建 `pypi`（可按需加保护规则）。
2. `cordis-meta` 目前在正式 PyPI 上尚不存在，需要先登记 pending publisher：登录 pypi.org → 账户设置 → Publishing → Add pending publisher，填项目名 `cordis-meta`、owner `jukanntenn`、repository `cordis-py`、workflow 文件名 `release.yml`、environment `pypi`。首次 tag 发布会自动创建项目；项目建立后，trusted publisher 移到项目设置里管理。若项目已存在，则直接在项目设置 → Publishing 里添加 trusted publisher。

正式发布走 Trusted Publishing，仓库里不存任何长期凭证。`.github/workflows/release.yml` 在 push `v*` tag 时触发，分两个 job 以缩小攻击面：

- **build**：checkout → `uv build` → 上传 `dist/` artifact；
- **publish**：下载 artifact → `uv publish --trusted-publishing always`。只有这个 job 持有 `id-token: write`，用 GitHub 的 OIDC token 换取 PyPI 短期 token，并绑定 GitHub environment `pypi`。

发布步骤：

```bash
# 提交 CHANGELOG 与升版本的改动
git commit -am "Release 0.1.0rc2"
# 创建附注 tag，tag 名 = v + 版本号
git tag -a v0.1.0rc2 -m "v0.1.0rc2"
# 推送分支与 tag，触发发布工作流
git push origin main v0.1.0rc2
```

随后在 Actions 查看 Release 运行结果，并到 `pypi.org/project/cordis-meta/` 确认页面。版本一经 PyPI 接受便永久占用，不能重发；`uv publish` 对失败重试是幂等的（已存在的相同文件自动跳过），直接重跑失败的 job 即可。后续改动一律进新版本。
