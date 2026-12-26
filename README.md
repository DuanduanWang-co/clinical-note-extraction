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

## 代码结构

```text
main.py / evaluate.py    入口
app/workflows/           流程：抽取 → 依据核查
app/services/            业务逻辑：抽取、核查
app/providers/           模型调用；只有这里能导入 openai（ruff 会检查）
app/core/                配置和提示词读取
app/schema.py            各层之间传递的数据格式
configs/prompts/         提示词，文件名带版本号
pipelines/               评测数据准备
```

已有版本的提示词不要改内容，要改就新建一个版本：评测缓存按版本号区分，改旧文件会读到过期结果。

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

第二条会调用 DeepSeek 并产生费用；结果缓存在 `outputs/cache/`，加 `--fresh` 可忽略缓存。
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

## 进度

- [x] 文本 → JSON
- [x] 原文依据核查
- [x] 评测脚本
- [x] 阶段 0：依赖锁定、代码检查、CI
- [x] 阶段 1a：评测数据的校验与准备
- [x] 阶段 1b：英文评测基线（中文评测暂缓）
- [x] 阶段 2：分层重构
- [ ] 阶段 3：核查、重抽、转人工的循环
- [ ] 阶段 4：API、数据库、鉴权
- [ ] 阶段 5：复核界面
- [ ] 阶段 6：部署与监控
