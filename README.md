# 质控现场指标核对系统

> 把当月指标 Excel 与院内/卫健委制度红线一对照，给出「这个数字到底偏没偏」「哪条红线被踩了」「先改哪几项」——可直接粘贴进医务月报、医保飞检材料、单病种台账。

质控科员每月要做的「翻指标 → 对红线 → 写整改」三件事，本系统把第一件和第二件自动化，第三件提供结构化清单与可核对台账。系统不诊断、不开方、不代签——所有结论由医务人员复核后才能定稿。

## 适用场景 / 目标岗位

| 岗位 | 什么时候用 | 得到什么 |
|------|------------|----------|
| 质控科员 / 医务科干事 | 单病种月报、抗菌药专项、院感月报截止前 | 异常残差表（哪个科室、哪个病种、哪个月、哪项指标超红线）+ 高/中/低整改优先级 + 可粘贴进月报的段落 |
| 医保办 / 病案室 | 卫健委 / 医保飞检前自查、制度红线变更后重算上月 | 历史所有 run 的台账（每次跑批留痕，含口径标签与复核人）+ 同 problem 复跑结果一致 |
| 信息科工程师 | 接口层接入院内指标月报后，需要验证「制度红线更新 → 上月数据是否还达标」 | HTTP 上传 Excel + JSON 一键核对 / CLI 一行命令跑通 / Web 看板浏览历史 run |

> **表格纪律**：本表只写岗位口语 + 业务时刻 + 可核对产出；HL7/REST 路径、字段名、webhook 参数等一律放到「命令 / API / 配置说明」。

## 能力要点

- **指标 → 红线 → 异常清单**：上传当月指标 Excel + 制度红线 JSON，自动算出每个（科室 × 单病种 × 月份 × 指标）的残差方向与偏离程度
- **优先级排序**：高/中/低三档分级，越界红线强制升级为高优先级；可粘贴进医务月报
- **整改台账可追溯**：每次核对落盘到 `runs/<run_id>.json`，含 problem 哈希、口径版本（policy_version）、复核人姓名与确认时间；append-only，不允许覆盖
- **同输入可复跑**：同一份 Excel + 同一份红线，跑两次结果一致；制度红线变更后重算上月，结果差异仅来自红线版本
- **三种使用方式**：CLI（`fqcheck solve ...`）、HTTP 上传（`POST /solve`）、Web 看板（htmx 表格 + 勾选复核）——同一条流水线

## 快速开始

```bash
# 1. 安装依赖
cd field-qc-check
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 2. 复制环境变量样例（可选；默认值即可跑通演示）
cp .env.example .env

# 3. 一键演示：脱敏样例 Excel + 红线 JSON → 求解 → 复核 → 导出整改清单
bash scripts/demo.sh

# 4. 验证
pytest tests/ -q
# 看到 "X passed" 即表示：脱敏样例加载、最小二乘核对、残差表生成、台账落盘、Excel 导出全部跑通
```

## 命令 / API / 配置说明

### CLI 子命令

| 子命令 | 用途 | 示例 |
|--------|------|------|
| `fqcheck solve <indicators.xlsx> <policy.json>` | 上传指标表与红线，跑一次核对，输出 run_id | `fqcheck solve tests/fixtures/indicators.xlsx config/policy.json` |
| `fqcheck list` | 列出整改台账中所有 run（run_id / 时间 / 口径版本 / 状态） | `fqcheck list` |
| `fqcheck show <run_id>` | 打印指定 run 的残差表 + 优先级摘要 | `fqcheck show 2026-08-001` |
| `fqcheck confirm <run_id> --reviewer <姓名>` | 推状态：proposed → confirmed（写复核人 + 确认时间） | `fqcheck confirm 2026-08-001 --reviewer 张医生` |
| `fqcheck export <run_id> --out <path>` | 导出整改清单 Excel（含复核人 + 确认时间 + 口径版本） | `fqcheck export 2026-08-001 --out 整改清单.xlsx` |

### HTTP 端点

| 方法 | 路径 | 用途 |
|------|------|------|
| POST | `/solve` | multipart 上传 `indicators.xlsx` + `policy.json` → 返回 `{ok, data: {run_id, residual_count, summary}}` |
| GET | `/runs/{id}` | 取残差表 + 摘要 JSON |
| POST | `/runs/{id}/confirm` | 推状态（body 必填 `reviewer`） |
| GET | `/runs/{id}/export` | 流式返回整改清单 Excel |

所有响应统一包装 `{ok, data, error}`；CORS 关；本轮不鉴权（生产环境请加前置网关）。

### 配置项

通过 `.env` 或环境变量：

| 变量 | 默认 | 含义 |
|------|------|------|
| `FIELD_QC_CONFIG_DIR` | `./config` | 红线 JSON / 优先级规则 YAML 所在目录 |
| `FIELD_QC_LEDGER_DIR` | `./runs` | 整改台账落盘目录 |
| `FIELD_QC_HOST` | `127.0.0.1` | HTTP 服务监听 |
| `FIELD_QC_PORT` | `8765` | HTTP 服务端口 |

## 典型场景

**场景一：单病种月报核对（质控科员）**

每月 5 号前收到 5 个临床科室上交的「单病种月报」Excel（5 科室 × 3 单病种 × 12 月 ≈ 180 行指标）。本月需要按院内红线（抗菌药使用率 ≤ 60%、平均住院日 ∈ [3, 14]、并发症率 ≤ 5%、死亡率 ≤ 1.5%）找出哪几条异常。

```bash
# 1) 把月报 Excel 拷到本地
# 2) 一行命令跑通
fqcheck solve 单病种月报-202608.xlsx config/policy.json --reviewer 李干事
# 3) 看高优先级清单
fqcheck show <输出的run_id> | head -50
# 4) 复核后确认
fqcheck confirm <run_id> --reviewer 李干事
# 5) 导出整改清单
fqcheck export <run_id> --out 8月整改清单.xlsx
```

预期产出：1 份 Excel，含「心内科-急性心梗-7 月-抗菌药使用率 71%」这样的具体异常行，可直接粘贴进医务月报异常段。

**场景二：抗菌药红线升级后重算上月（信息科）**

卫健委 8 月发布新文件，抗菌药使用率红线由 60% 收紧到 50%。需要用新红线重算 7 月数据，看哪些科室本来「刚刚达标」现在「已超线」。

```bash
# 1) policy_v2.json 是新红线（policy_version=v2）
# 2) 重跑 7 月数据；同源 Excel 不变
fqcheck solve 7月指标.xlsx config/policy_v2.json --reviewer 王工
# 3) 对比 v1（60%）和 v2（50%）两次 run 的高优先级清单差异
#    - v1 run 中"刚好达标"的几条 → 在 v2 run 中变为"已越界" → 高优先级
# 4) 把 v2 run 导出，作为制度变更后的最新台账
```

预期产出：1 份台账，附口径版本 `policy_version=v2`、复核人「王工」、确认时间——飞检时可直接出示「红线更新 → 历史数据已按新口径重核」的证据链。

## 输出样例

**`fqcheck show <run_id>` 终端片段**（脱敏）：

```
run_id: 2026-08-001
policy_version: 1.2.0
reviewer: 李干事
confirm_at: 2026-08-25 14:32:11

摘要：
  high  : 7 条
  med   : 12 条
  low   : 38 条

Top 5 高优先级：
  1. 心内科 / 急性心梗 / 2026-07 / antibiotic_use_rate
     观测=71.2%  基线=58.4%  残差=+12.8  z_score=3.41  →  越界（红线 ≤ 60%）
  2. 呼吸科 / 社区获得性肺炎 / 2026-07 / avg_los_days
     观测=15.6   基线=10.2   残差=+5.4   z_score=2.87  →  越界（红线 ∈ [3,14]）
  ...
```

**导出 Excel 字段**：

| 字段 | 含义 |
|------|------|
| department_code / department_name | 科室编码 / 名称 |
| disease_icd10 | 单病种 ICD-10 |
| month | 数据月份 |
| indicator | 指标英文键 |
| observed / baseline / residual / z_score | 观测值 / 基线 / 残差 / Z 分数 |
| priority | 高 / 中 / 低 |
| source | 口径版本来源（如 `policy@1.2.0 + indicators@医务科2026-08`） |
| reviewer / confirm_at | 复核人 / 确认时间（confirm 后填充） |

## 架构与数据流

```
┌──────────────────┐    ┌──────────────────┐
│  indicators.xlsx │    │   policy.json    │
│  (脱敏月报)       │    │   (制度红线)      │
└────────┬─────────┘    └────────┬─────────┘
         │                       │
         ▼                       ▼
   ┌─────────────────────────────────────┐
   │   dsl/loaders.py  →  ProblemSpec    │  ← 列名归一 / 缺字段标 unobserved /
   │   (DSL 加载器)                       │     唯一键冲突报错 / 口径标签注入
   └────────────────┬────────────────────┘
                    │ Problem / ParameterBlock / Bound / ResidualBlock
                    ▼
   ┌─────────────────────────────────────┐
   │   核对引擎/                          │
   │   ├ baseline.py  (滚动基线)           │  ← 同科室同病种历史同期均值
   │   ├ weight.py    (权重)              │  ← 缺字段降权到 0.1
   │   ├ bounds.py    (bound 预检)         │  ← 冲突项单独标 infeasible
   │   ├ fit.py       (最小二乘核对)       │  ← 基于历史基线的拟合核对
   │   ├ partition.py (分块并行)           │  ← 按 (科室, 病种) 分块
   │   ├ residual.py  (残差表生成)         │  ← 残差方向 + Z 分数
   │   ├ priority.py  (优先级规则)         │  ← 高/中/低
   │   └ _naive.py    (基础对照实现)       │  ← top-10 重合度 ≥ 80%
   └────────────────┬────────────────────┘
                    │ ResidualRow[] + 核对结果
                    ▼
   ┌─────────────────────────────────────┐
   │   ledger/                           │
   │   ├ hash.py      (problem 哈希)      │  ← sha256(canonical_json(problem))
   │   ├ store.py     (run 落盘)          │  ← runs/<run_id>.json
   │   └ state.py     (状态机)            │  ← proposed → confirmed → exported
   └────────────────┬────────────────────┘
                    │ RunRecord
                    ▼
   ┌─────────────────────────────────────┐
   │   cli/   fqcheck solve/show/...      │  ← 命令行
   │   web/   FastAPI + Jinja2 + htmx    │  ← HTTP 上传 + 看板
   └─────────────────────────────────────┘
```

## 安全与合规边界

- **不输出诊疗建议**：系统只产出「哪些指标偏离红线、偏离方向、严重程度」，不给出诊断、不开方、不推荐治疗方案
- **不自动写入 EMR/HIS**：所有结论以「台账 + Excel」形式落地，医务人员复核（`reviewer` 字段 + `confirm_at` 时间戳）后才视为生效
- **不代签**：不存在自动签名 / 电子签章路径；任何对外报送仍由医务人员人工完成
- **脱敏样例**：演示数据中所有科室编号、病种编码、人名均为脱敏占位，不含真实患者信息

## 项目结构

```
field-qc-check/
├── README.md
├── pyproject.toml
├── requirements.txt
├── .env.example
├── .gitignore
├── qrcode.jpg
├── scripts/
│   └── demo.sh                # 一键跑通演示：脱敏样例 → 求解 → 复核 → 导出
├── docs/
│   └── screenshots/           # Web 看板截图
├── field_qc_check/
│   ├── __init__.py
│   ├── dsl/                   # 声明式 Problem DSL：Problem / ParameterBlock / Bound / ResidualBlock
│   ├── schemas/               # pydantic + jsonschema：指标 Excel 行 / 红线 JSON / ProblemSpec
│   ├── 核对引擎/                # 基线 / 权重 / bound / 拟合 / 分块 / 残差 / 优先级
│   ├── ledger/                # append-only 整改台账 + 状态机
│   ├── web/                   # FastAPI + Jinja2 + htmx 看板
│   └── cli/                   # fqcheck {solve,list,show,confirm,export}
└── tests/
    ├── fixtures/              # 脱敏样例 Excel / JSON
    └── test_*.py              # 按模块拆分的 pytest 测试
```

## License

MIT

---

## 关注我们

欢迎扫码关注公众号，获取项目更新与交流加群：

![关注我们](qrcode.jpg)