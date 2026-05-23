# ielts-vocab-study

IELTS/TOEFL 学术词汇学习 CLI（间隔复习、日报、错题本、CSV 导出）。

## 目录同步策略

| 路径 | 角色 |
|------|------|
| `%USERPROFILE%\.claude\skills\ielts-vocab-study\` | **唯一源码**（只在这里改） |
| `%USERPROFILE%\.cursor\skills\ielts-vocab-study\` | **目录联接** → 指向上方源码（Cursor 自动同步） |
| `%USERPROFILE%\.codex\skills\ielts-vocab-study\` | **独立副本**，勿改、勿联接（与 Cursor 开发解耦） |

在 `.claude\skills\ielts-vocab-study` 保存后，Cursor 路径即时生效；**不要**编辑或同步到 `.codex\skills\ielts-vocab-study`。

### 仅重建 Cursor 联接

```powershell
$src = "$env:USERPROFILE\.claude\skills\ielts-vocab-study"
$t   = "$env:USERPROFILE\.cursor\skills\ielts-vocab-study"
if (Test-Path $t) { Remove-Item -LiteralPath $t -Recurse -Force }
cmd /c mklink /J "$t" "$src"
```

## 使用

重载 Cursor 后触发：`/ielts-vocab-study`，或「学新词」「复习词汇」「今日进度」等。

## 数据库

默认：`%USERPROFILE%\.codex\data\ielts-vocab-study\study.sqlite`（与 skill 安装路径无关，Cursor/Codex 可共用进度文件）。

## 快速验证（Cursor / 源码路径）

```powershell
$env:PYTHONIOENCODING='utf-8'
$skill = "$env:USERPROFILE\.claude\skills\ielts-vocab-study"
py "$skill\scripts\vocab.py" --format text stats
py "$skill\tests\test_vocab_cli.py"
```

## 依赖

- Python 3（建议 3.11+）
- 可选：`uv`（见 `SKILL.md`）
