# Development

[TOC]

## 环境

- Python >= 3.12
- uv >= 0.13.10
- prek

uv 统一管理 Python 版本和虚拟环境，Python 3.12 及以上（`.python-version` 锁定默认版本）由其自动安装；prek 通过 `uv tool install prek` 安装。pytest、ruff、ty 等开发工具都在 `.venv` 内，无需单独安装。

## 命令

### 初始化

```bash
# 创建 .venv，可编辑安装本项目并装好 dev 组开发工具，版本全部由 uv.lock 锁定；换机器或拉取依赖变更后重跑
uv sync --group dev
```

### 依赖管理

```bash
# 添加运行时依赖
uv add <包名>
# 添加开发工具到 dev 组
uv add --group dev <包名>
# 校验 uv.lock 与 pyproject.toml 一致
uv lock --check
```

`uv add` 会同步更新 `uv.lock`，提交时两者一起带上。Dependabot 每周自动升级开发依赖和 Actions 版本（运行时依赖 `typing-extensions` 除外，由人工把关）。

### 代码检查

```bash
# Lint（含 import 排序）
uv run ruff check .
# 格式化
uv run ruff format .
# 类型检查（整仓检查，不能只查单个文件）
uv run ty check
```

### 测试

```bash
# 跑全部测试并输出分支覆盖率
uv run pytest
# 快速跑测试，跳过覆盖率
uv run pytest -q --no-cov
```

### Git 钩子

```bash
# 安装 prek 到全局工具环境
uv tool install prek
# 安装 Git 钩子，每个仓库只需执行一次
prek install
# 手动全量检查
prek run --all-files
```

钩子通过 `uv run --locked` 调用工具，保证各机器用的是 `uv.lock` 锁定的同一批版本。
