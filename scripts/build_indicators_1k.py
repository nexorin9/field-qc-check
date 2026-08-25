"""生成 1000 行脱敏指标 Excel fixture。

5 科室 × 5 单病种 × 40 月 = 1000 行；含：
- ~5% unobserved 行（缺字段）；
- ~3% bound 冲突行（越红线）；
- 其余正常观测，数值在政策红线附近随机分布。
"""

from __future__ import annotations

import random
from pathlib import Path

import pandas as pd

FIXTURE_PATH = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "indicators_1k.xlsx"

DEPARTMENTS = [
    ("D001", "呼吸内科"),
    ("D002", "心血管内科"),
    ("D003", "内分泌科"),
    ("D004", "普通外科"),
    ("D005", "骨科"),
]

# ICD-10 placeholder 形式（demo 用，禁与真实患者混用）
DISEASES = [
    "J18.901",  # 社区获得性肺炎
    "I63.9",    # 脑梗死
    "E11.9",    # 2 型糖尿病
    "K35.80",   # 急性阑尾炎
    "M17.11",   # 单侧膝关节骨关节炎
]

# 2023-09 到 2026-12 共 40 个月
def _month_iter(start: str, count: int) -> list[str]:
    sy, sm = int(start[:4]), int(start[5:7])
    months: list[str] = []
    y, m = sy, sm
    for _ in range(count):
        months.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            m = 1
            y += 1
    return months


MONTHS = _month_iter("2023-09", 40)


def _normal_observation(rng: random.Random, indicator: str) -> float:
    """按 indicator 的政策红线范围生成「正常观测值」。

    数值在 bound 内随机分布（让 least_squares 有解）。
    """

    if indicator == "outpatient_count":
        return float(rng.randint(80, 250))
    if indicator == "inpatient_count":
        return float(rng.randint(20, 90))
    if indicator == "avg_los_days":
        return round(rng.uniform(4.0, 12.0), 1)
    if indicator == "antibiotic_use_rate":
        return round(rng.uniform(30.0, 58.0), 1)
    if indicator == "complication_rate":
        return round(rng.uniform(0.5, 4.0), 2)
    if indicator == "readmission_30d":
        return round(rng.uniform(1.0, 6.5), 2)
    if indicator == "mortality":
        return round(rng.uniform(0.0, 1.2), 2)
    return 0.0


def _violation_observation(rng: random.Random, indicator: str) -> float:
    """生成越红线观测值（让 bound_violated / priority=high 触发）。"""

    if indicator == "antibiotic_use_rate":
        return round(rng.uniform(65.0, 85.0), 1)
    if indicator == "complication_rate":
        return round(rng.uniform(5.5, 9.0), 2)
    if indicator == "readmission_30d":
        return round(rng.uniform(8.5, 14.0), 2)
    if indicator == "mortality":
        return round(rng.uniform(1.6, 3.5), 2)
    if indicator == "avg_los_days":
        # 越 upper (14)
        return round(rng.uniform(14.5, 22.0), 1)
    return _normal_observation(rng, indicator)


def build() -> Path:
    rng = random.Random(42)  # 固定种子 → 可复现
    rows: list[dict] = []
    indicators = [
        "outpatient_count",
        "inpatient_count",
        "avg_los_days",
        "antibiotic_use_rate",
        "complication_rate",
        "readmission_30d",
        "mortality",
    ]

    for dept_code, dept_name in DEPARTMENTS:
        for disease in DISEASES:
            for month in MONTHS:
                row: dict = {
                    "department_code": dept_code,
                    "department_name": dept_name,
                    "disease_icd10": disease,
                    "month": month,
                }
                # 5% unobserved：随机丢一个指标字段
                missing_indicator = (
                    rng.choice(indicators) if rng.random() < 0.05 else None
                )
                # 3% 越界：随机挑一个百分比指标越红线
                violation_indicator = (
                    rng.choice(
                        [
                            "antibiotic_use_rate",
                            "complication_rate",
                            "readmission_30d",
                            "mortality",
                            "avg_los_days",
                        ]
                    )
                    if rng.random() < 0.03
                    else None
                )

                for ind in indicators:
                    if ind == missing_indicator:
                        row[ind] = None
                    elif ind == violation_indicator:
                        row[ind] = _violation_observation(rng, ind)
                    else:
                        row[ind] = _normal_observation(rng, ind)

                rows.append(row)

    df = pd.DataFrame(rows)
    assert len(df) == 1000, f"预期 1000 行，实际 {len(df)}"

    FIXTURE_PATH.parent.mkdir(parents=True, exist_ok=True)
    df.to_excel(FIXTURE_PATH, index=False)
    return FIXTURE_PATH


if __name__ == "__main__":
    p = build()
    print(f"已生成 fixture：{p}")
    print(f"行数：{len(pd.read_excel(p))}")