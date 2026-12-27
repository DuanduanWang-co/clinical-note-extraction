# 病历结构化抽取与依据核查

用 DeepSeek 从病历文本中抽取诊断、用药、过敏史和异常结果，并核查每一条能否在原文中找到依据。

> 仅供学习演示，不用于临床决策。示例病例均为虚构。
> 病历文本会发送到 DeepSeek 的外部 API，请勿输入真实患者数据。

## 安装

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
copy .env.example .env   # 然后填入 DEEPSEEK_API_KEY
```

依赖版本锁定在 `constraints.txt`。只运行、不开发时，装 `requirements.txt` 即可。

## 运行

```powershell
.venv\Scripts\python main.py data/sample_note.txt
```

## API

先创建一个使用者（密钥只显示一次），再启动服务：

```powershell
.venv\Scripts\python manage.py add 张三 --role user
.venv\Scripts\python -m uvicorn app.api.main:create_app --factory
```

启动后打开 <http://127.0.0.1:8000/docs> 查看和试用接口：先点 Authorize 填入密钥。提交病历会调用 DeepSeek 并产生费用。

| 接口 | 作用 |
|---|---|
| `POST /v1/extractions` | 提交 `{"note": "病历原文", "language": "zh"}`（或 `"en"`），返回 202 和编号 |
| `GET /v1/extractions/{id}` | 查询状态：`queued`、`running`、`succeeded`、`failed`；完成后包含结果 |
| `GET /health` | 服务是否在运行 |

- 同时处理 2 篇，最多排队 20 篇，超出时返回 503。病历最长 20,000 字符。
- **还没有 HTTPS，只能在本机使用**，不要加 `--host` 对外开放：密钥和病历会明文传输。
- 每条结果都记录所用的模型和提示词版本。

### 鉴权

除 `/health` 和文档页外，每个请求都要带请求头 `Authorization: Bearer <密钥>`，否则返回 401。

| 角色 | 权限 |
|---|---|
| `user`（默认） | 提交病历，查看自己提交的结果 |
| `reviewer` | 提交病历，查看所有人的结果 |

- 查询别人的结果和不存在的编号，都返回同样的 404。
- `manage.py` 还有 `rotate`（换密钥，旧的失效；已停用的会重新启用）、`disable`（停用）和 `list`。
  服务运行时也能用，立即生效。停用前已经提交的任务仍会执行。
- 数据库只存密钥的哈希，丢了只能换新的。

### 数据库

病历、进度和结果保存在 SQLite 文件 `data/app.db`（不入库），可用 `.env` 里的 `DATABASE_PATH` 更换位置。

- 服务重启后结果仍在，排队中的任务会继续执行（会调用 DeepSeek）。
- 重启时正在执行的任务标为失败，不自动重跑，避免重复付费；需要时重新提交。
- 同一时间只能运行一个服务，重复启动会报错，也不要加 `--workers`。备份文件前先停止服务。
- **病历以明文保存，且不会自动删除。** 停止服务后删除 `data/app.db` 即可清空（使用者也会一起删除）。
- 要改表结构时，在 `app/repositories/store.py` 的 `MIGRATIONS` 末尾追加，启动时自动升级，已有数据保留。

## 代码结构

```text
main.py / evaluate.py    入口
manage.py                管理使用者和访问密钥
app/api/                 HTTP 接口：请求和响应格式、路由
app/workflows/           流程：抽取 → 依据核查 → 修正 → 转人工（补漏可选）；后台任务
app/repositories/        数据库读写
app/services/            业务逻辑：抽取、核查、密钥
app/providers/           模型调用；只有这里能导入 openai（ruff 会检查）
app/core/                配置和提示词读取
app/schema.py            各层之间传递的数据格式
configs/prompts/         提示词，文件名带版本号
pipelines/               评测数据准备
```

已有版本的提示词不要改内容，要改就新建一个版本：评测缓存按版本号区分，改旧文件会读到过期结果。

## 流程

1. **抽取**：输出被截断或格式不对时，带着原因重问，最多 2 次。
2. **依据核查**：依据必须是原文片段，名称必须在依据里。
3. **修正**：只重问不合格的条目，最多两轮，修正后重新核查。改名丢掉关键词的修正会被拒绝。
4. **转人工**：仍不合格的条目标为 `[复核]` 或 `[无依据]`。

只有依据是编造的条目才允许模型删除，并且会列出来。中途失败时，保留已有结果并提示。

**补漏**（在依据核查之后再问一次有没有遗漏）默认关闭，加 `--recall` 打开，补出的条目标为 `[补漏]`，
一律转人工。关闭的原因见下面的实测结果。

## 检查

```powershell
.venv\Scripts\python -m ruff check .
.venv\Scripts\python -m pytest
```

两项都不需要 API key。推送到 GitHub 后，CI 会自动运行它们。

## 评测

把 MACCROBAT2020 解压到 `data/external/maccrobat/`（不入库），然后运行：

```powershell
.venv\Scripts\python -m pipelines.prepare_data
.venv\Scripts\python evaluate.py --split dev --limit 3
```

第一条在本地校验标注，并生成 `data/processed/` 下的 `dev.jsonl`、`test.jsonl` 和 `report.json`；
发现错误时会列出原因，且不写入任何文件。

第二条会调用 DeepSeek 并产生费用；结果缓存在 `outputs/cache/`，加 `--fresh` 可忽略缓存，
加 `--offline` 则只用缓存、保证不产生费用。加 `--agent` 评测完整流程（默认只评测单次抽取），
再加 `--recall` 则包含补漏。
开发集 20 篇用于调提示词，测试集 50 篇只用于最终验收。

### 英文基线（开发集 20 篇，v2 提示词）

| 指标 | 准确率 | 召回率 |
|---|---|---|
| 诊断/异常 | 67.5% | 79.5% |
| 诊断/异常，排除检查/化验 | 81.4% | 79.5% |
| 用药 | 97.7% | 76.6% |

匹配上的条目中，状态正确率为 94.8%。

“排除检查/化验”：数据集把检查和化验标在单独的类别里，抽到它们时不算对也不算错。
两种口径都要看，不要只报较高的那个。

### 完整流程（开发集 20 篇，v2 提示词）

| 指标 | 单次抽取 | 修正（默认） | 修正 + 补漏 |
|---|---|---|---|
| 诊断/异常召回率 | 79.5% | 80.0% | 81.9% |
| 诊断/异常准确率，排除检查/化验 | 81.4% | 82.3% | 80.4% |
| 用药召回率 | 76.6% | 76.6% | 76.6% |
| 用药准确率 | 97.7% | 97.7% | 96.6% |
| 模型调用次数 | 20 | 42 | 62 |

- “修正（默认）”一列是估算：从“修正 + 补漏”的结果里去掉补漏条目得到，没有单独调用模型重跑。
- 补漏新增的条目只有 38.1%（8/21）是对的，用药没有补到一条正确的，所以默认关闭。
- 各列相差不大，20 篇不足以证明完整流程的准确率或召回率高于单次抽取。

## 进度

- [x] 文本 → JSON
- [x] 原文依据核查
- [x] 评测脚本
- [x] 阶段 0：依赖锁定、代码检查、CI
- [x] 阶段 1a：评测数据的校验与准备
- [x] 阶段 1b：英文评测基线（中文评测暂缓）
- [x] 阶段 2：分层重构
- [x] 阶段 3a：修正、转人工的流程，补漏可选
- [x] 阶段 3b：在开发集上实测效果，补漏改为默认关闭
- [x] 阶段 4a：API
- [x] 阶段 4b：数据库
- [x] 阶段 4c：鉴权
- [ ] 阶段 5：复核界面
- [ ] 阶段 6：部署与监控
