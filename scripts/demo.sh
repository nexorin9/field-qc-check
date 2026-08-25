#!/usr/bin/env bash
# 一键演示：脱敏样例 → 求解 → 残差查看 → 复核 → 导出整改清单 Excel
# 使用方法：
#   bash scripts/demo.sh
# 退出码：0 表示端到端跑通；非 0 表示某一步失败。
# 演示产物 demo-output.xlsx 落在项目子目录根（与 README 同级）。

set -euo pipefail

# 切换到脚本所在目录的上一级（项目子目录根），保证相对路径稳定。
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${PROJECT_ROOT}"

# 虚拟环境（如有）激活
if [[ -d "${PROJECT_ROOT}/.venv" ]]; then
    # shellcheck disable=SC1091
    source "${PROJECT_ROOT}/.venv/bin/activate"
fi

# CLI 入口：通过 `python -m` 触发，无需 pip install -e
CLI_CMD=(python -m field_qc_check.cli.main)

# 环境变量兜底：保证非 TTY 场景下 reviewer 有值（ledger 审计字段必填）
export FIELD_QC_DEFAULT_REVIEWER="${FIELD_QC_DEFAULT_REVIEWER:-demo}"
# 演示台账落盘目录（避免污染仓库自带 runs/）
export FIELD_QC_LEDGER_DIR="${FIELD_QC_LEDGER_DIR:-${PROJECT_ROOT}/runs}"

# 演示产物路径
DEMO_OUTPUT="${PROJECT_ROOT}/demo-output.xlsx"
INDICATORS="${PROJECT_ROOT}/tests/fixtures/indicators.xlsx"
POLICY="${PROJECT_ROOT}/tests/fixtures/policy.json"

# 路径存在性校验
if [[ ! -f "${INDICATORS}" ]]; then
    echo "[demo] 缺少脱敏样例：${INDICATORS}" >&2
    exit 10
fi
if [[ ! -f "${POLICY}" ]]; then
    echo "[demo] 缺少制度红线样例：${POLICY}" >&2
    exit 11
fi

# 清理旧产物（便于重复运行）
rm -f "${DEMO_OUTPUT}"

echo "[demo] 1/4 solve：上传指标 Excel + 红线 JSON"
SOLVE_OUT="$("${CLI_CMD[@]}" solve "${INDICATORS}" "${POLICY}" --reviewer demo 2>&1)"
echo "${SOLVE_OUT}"
RUN_ID="$(echo "${SOLVE_OUT}" | grep -Eo 'run_id[ \t]*[:=][ \t]*[A-Za-z0-9_-]+' | head -n1 | awk -F'[ \t]*[:=][ \t]*' '{print $2}')"
if [[ -z "${RUN_ID:-}" ]]; then
    echo "[demo] 未解析到 run_id，退出" >&2
    exit 12
fi
echo "[demo] run_id = ${RUN_ID}"

echo "[demo] 2/4 show：查看残差表 + 优先级摘要"
"${CLI_CMD[@]}" show "${RUN_ID}"

echo "[demo] 3/4 confirm：复核推状态 proposed → confirmed"
"${CLI_CMD[@]}" confirm "${RUN_ID}" --reviewer demo

echo "[demo] 4/4 export：导出整改清单 Excel"
"${CLI_CMD[@]}" export "${RUN_ID}" --out "${DEMO_OUTPUT}" --reviewer demo

# 验证产物存在
if [[ ! -f "${DEMO_OUTPUT}" ]]; then
    echo "[demo] 导出失败：${DEMO_OUTPUT} 不存在" >&2
    exit 13
fi

# 校验 Excel 含 ≥ 1 条 high 残差
HIGH_COUNT="$(python - <<PY
from openpyxl import load_workbook
wb = load_workbook("${DEMO_OUTPUT}", read_only=True, data_only=True)
ws = wb.active
header = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
priority_col = header.index("priority") if "priority" in header else None
if priority_col is None:
    print("0")
else:
    n = 0
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row[priority_col] == "high":
            n += 1
    print(n)
PY
)"
if [[ "${HIGH_COUNT}" -lt 1 ]]; then
    echo "[demo] 导出 Excel 中 high 残差数 = ${HIGH_COUNT}，应 ≥ 1" >&2
    exit 14
fi

echo "[demo] 端到端通过：${DEMO_OUTPUT}（含 ${HIGH_COUNT} 条 high 残差）"
exit 0