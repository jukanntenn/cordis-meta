---
name: releasing
description: >
  Execute the cordis-meta release process (PyPI project `cordis-meta`): publish a new version to
  PyPI, create a release, bump version numbers, "release v0.1.0", "publish a new version",
  "cut a release", "发个版", "发布新版本", "准备发版", or CHANGELOG updates combined
  with version bumping in this project.
---

# 发布流程

安全发布流程：版本号与 CHANGELOG 经确认后落在 main，tag 推送触发 release.yml 经 Trusted Publishing 发布到 PyPI。命令与原理详见 [docs/deployment.md](../../../docs/deployment.md)，本 skill 负责按序执行并把关。

**铁律**：每步先校验再前进；失败时报告问题 + 建议，然后 STOP——绝不自动修复；绝不 `--no-verify`、绝不 force push。任何 PAUSE 只认明确肯定答复（ok / 确认 / yes / 行 / 好的 / LGTM / 没问题 / 可以 / proceed），沉默、含糊、答非所问一律不算同意，拿不准就再问。

## 前置检查

- `git status` 干净；`git fetch origin && git status -sb` 不落后 origin/main；venv 缺失先 `uv sync --group dev`
- `uv version` 当前版本；`git describe --tags --abbrev=0` 最近 tag
- 无 tag 即首次发布：以 `git rev-list --max-parents=0 HEAD` 为 CHANGELOG 基线，并执行下文「发布工作流校验」中的首次发布配置

## 质量门禁

```bash
prek run --all-files   # ruff、ty、uv lock --check 等，与 CI lint 一致
uv run pytest          # 全部测试 + 覆盖率
```

失败 → 报告哪项失败 + 具体违规，STOP。

## 版本号

自 `<baseline>..HEAD` 归纳提交（跳过 merge 提交），然后确定版本：

- 用户给了版本号 → 校验，结果作为**非约束性建议**（用户可否决任何警告）：
  1. PEP 440 格式 `X.Y.Z` 或 `X.Y.ZrcN`——没有连字符，`X.Y.Z-rc.N` 非法
  2. 按 PEP 440 排序高于当前版本（下一版本的预发布排在该版本之下）
  3. 跳过中间版本 → 软警告，不阻断
  4. `git tag -l "v<版本>"` 为空，且 PyPI 未占用（`https://pypi.org/pypi/cordis-meta/json` 返回 404 即项目不存在；200 则核对版本列表——版本号一经发布永久占用）
- 用户没给 → 按 semver 原则推荐并**展示推理**（patch=修复、minor=功能、major=破坏性；0.x 默认以 rc 发布）

**PAUSE——确认版本号**，明确同意后 `uv version <版本>` 写入（更新 pyproject.toml 并重新锁定 uv.lock），再以 `uv version` 验证输出新版本。

## CHANGELOG

从提交记录起草条目，经用户过目后插入 `## [Unreleased]` 之下（Unreleased 留空、保持在顶部），格式 `## [X.Y.ZrcN] - YYYY-MM-DD` + `### Added / Changed / Fixed`，并验证插入位置正确：

- 空小节整段省略；首次发布把 Unreleased 下的占位描述折叠进条目
- 每条一句话写使用者感受到的变化，不提实现细节；chore、CI、重构、依赖升级完全省略

## 文档一致性

核对 README 的安装与用法示例对应当前 API、docs/*.md 的命令与项目实际配置一致、互链不指向缺失文件。发现不一致 → 报告并 STOP。

## 构建预检

```bash
uv build --clear
ls dist/           # 恰好有 cordis_meta-X.Y.ZrcN-*.whl 与 cordis_meta-X.Y.ZrcN.tar.gz
uv publish --publish-url https://test.pypi.org/legacy/ --dry-run   # 元数据校验：不上传、无需凭证
```

失败 → 报告，STOP。

## 发布确认

展示小结（版本 / CHANGELOG / 文档 / 构建预检），请求确认。**tag 推送即发布触发器**，此确认同时覆盖落地 main 与发布 PyPI，之后不再有确认点。

## 发布工作流校验

release.yml 必须具备 deployment.md 描述的结构：`v*` 触发、build/publish 两 job 分离、publish 持 `id-token: write` 并执行 `uv publish --trusted-publishing always`。缺失或不完整 → 报告、说明预期，经用户确认后才能继续。

首次发布还需（非首次跳过）：

1. GitHub environment `pypi` 已创建：`gh api repos/jukanntenn/cordis-meta/environments/pypi --jq .name`，404 → 报告并去 Settings → Environments 创建
2. PyPI pending publisher 已登记：无 API 可查，请用户在 https://pypi.org/manage/account/publishing/ 核对五字段（项目名 `cordis-meta`、owner `jukanntenn`、repository `cordis-meta`、workflow `release.yml`、environment `pypi`）；缺任一项 → STOP 等登记完成

## 落地与发布

```bash
git switch main && git pull --ff-only       # 发布从当前 main 切出
git add pyproject.toml uv.lock CHANGELOG.md
git commit -m "Release X.Y.ZrcN"            # 钩子失败 → 报告输出，STOP
git push origin main
git tag -a vX.Y.ZrcN -m "Release X.Y.ZrcN"  # tag 名 = v + PEP 440 版本号
git tag -l "vX.Y.ZrcN"                      # 必须恰好返回该 tag；已存在 → 报告，STOP
git push origin vX.Y.ZrcN                   # 被拒 → 报告，STOP
```

tag 打在 main 上的发布提交；推 tag（而非推分支）才触发发布，发布同意已取得，此处不再停顿。随后给出监控地址：Actions `https://github.com/jukanntenn/cordis-meta/actions/workflows/release.yml`、PyPI `https://pypi.org/project/cordis-meta/`。

## 发布后验证

1. Actions 的 build 与 publish 两个 job 全绿：`gh run list --workflow release.yml --limit 1`
2. PyPI 项目页出现新版本，从 PyPI 安装冒烟的命令见 deployment.md；`uv version` 显示新版本

回滚按阶段：已提交未推送 → 本地改写；已推 main 未打 tag → 尚未发布，追加修正提交；tag 已推但 workflow 失败 → 读失败日志，上传类失败直接重跑 job（`uv publish` 幂等）；已发布 → yank 该版本并以新版本修复，版本号永久占用、重发不可能。
