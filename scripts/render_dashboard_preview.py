"""渲染 Web 看板示意截图（docs/screenshots/dashboard.png）。

不在生产路径上运行；只供 README 视觉参考。实际看板请运行：
  python -m field_qc_check.web.app
后用浏览器访问 /runs/{id}。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
from matplotlib import font_manager

# 注册系统中文字体（macOS 默认）
_CANDIDATE_FONTS = [
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
]
for fp in _CANDIDATE_FONTS:
    if Path(fp).exists():
        try:
            font_manager.fontManager.addfont(fp)
            font_manager.fontManager.findfont("STHeiti", fallback_to_default=False)
            plt.rcParams["font.sans-serif"] = ["STHeiti", "Arial Unicode", "DejaVu Sans"]
            break
        except Exception:
            continue
plt.rcParams["axes.unicode_minus"] = False

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "screenshots" / "dashboard.png"


def render() -> Path:
    OUT.parent.mkdir(parents=True, exist_ok=True)

    fig, ax = plt.subplots(figsize=(14, 7))
    ax.axis("off")

    # 顶部：标题 + 筛选器
    ax.text(
        0.02, 0.96, "质控现场指标核对系统  ·  Run 2026-08-001  ·  policy@1.2.0",
        transform=ax.transAxes, fontsize=14, fontweight="bold", color="#1f2937",
    )
    ax.text(
        0.02, 0.91, "筛选：",
        transform=ax.transAxes, fontsize=10, color="#374151",
    )
    # 筛选胶囊
    chips = [("全部", False), ("高", True), ("中", True), ("低", True)]
    chip_x = 0.07
    for label, active in chips:
        color = "#dc2626" if active else "#e5e7eb"
        text_color = "white" if active else "#374151"
        ax.add_patch(mpatches.FancyBboxPatch(
            (chip_x, 0.905), 0.045, 0.025,
            boxstyle="round,pad=0.005", transform=ax.transAxes,
            facecolor=color, edgecolor="none",
        ))
        ax.text(chip_x + 0.022, 0.918, label,
                transform=ax.transAxes, ha="center", va="center",
                fontsize=9, color=text_color)
        chip_x += 0.05

    # 表头
    headers = ["科室", "病种 (ICD-10)", "月份", "指标", "观测", "基线", "残差", "Z", "优先级", "复核"]
    cols_x = [0.02, 0.12, 0.24, 0.30, 0.46, 0.55, 0.63, 0.72, 0.78, 0.88]
    header_y = 0.85
    ax.add_patch(mpatches.Rectangle((0.015, header_y - 0.005), 0.97, 0.04,
                                    transform=ax.transAxes,
                                    facecolor="#f3f4f6", edgecolor="#d1d5db"))
    for hx, hh in zip(cols_x, headers):
        ax.text(hx + 0.005, header_y + 0.012, hh,
                transform=ax.transAxes, fontsize=9,
                fontweight="bold", color="#374151")

    # 数据行（脱敏）
    rows = [
        ("心内科", "I21 急性心梗", "2026-07", "antibiotic_use_rate", "71.2%", "58.4%", "+12.8", "3.41", "high"),
        ("呼吸科", "J18 社区获得性肺炎", "2026-07", "avg_los_days", "15.6", "10.2", "+5.4", "2.87", "high"),
        ("神内科", "I63 脑梗死", "2026-07", "complication_rate", "7.3%", "3.8%", "+3.5", "2.45", "high"),
        ("心内科", "I21 急性心梗", "2026-06", "mortality", "1.8%", "1.0%", "+0.8", "2.10", "high"),
        ("消化科", "K92 消化道出血", "2026-07", "avg_los_days", "12.1", "9.5", "+2.6", "1.72", "med"),
        ("内分泌", "E11 糖尿病", "2026-07", "antibiotic_use_rate", "55.4%", "50.1%", "+5.3", "1.55", "med"),
        ("肾内科", "N18 慢性肾病", "2026-07", "readmission_30d", "8.6%", "6.2%", "+2.4", "1.48", "med"),
        ("心内科", "I21 急性心梗", "2026-07", "avg_los_days", "11.4", "10.8", "+0.6", "0.51", "low"),
    ]

    row_h = 0.055
    y = header_y - row_h
    priority_color = {"high": "#dc2626", "med": "#f59e0b", "low": "#10b981"}
    priority_label = {"high": "高", "med": "中", "low": "低"}
    for i, row in enumerate(rows):
        if i % 2 == 1:
            ax.add_patch(mpatches.Rectangle((0.015, y), 0.97, row_h,
                                            transform=ax.transAxes,
                                            facecolor="#fafafa", edgecolor="none"))
        for cx, val in zip(cols_x, row):
            ax.text(cx + 0.005, y + row_h / 2, val,
                    transform=ax.transAxes, fontsize=8.5, va="center", color="#1f2937")
        # 优先级徽章
        prio = row[8]
        ax.add_patch(mpatches.FancyBboxPatch(
            (cols_x[8] + 0.005, y + row_h / 2 - 0.012), 0.05, 0.024,
            boxstyle="round,pad=0.002", transform=ax.transAxes,
            facecolor=priority_color[prio], edgecolor="none"))
        ax.text(cols_x[8] + 0.03, y + row_h / 2, priority_label[prio],
                transform=ax.transAxes, fontsize=8.5, ha="center", va="center",
                color="white", fontweight="bold")
        # 复核勾选框
        ax.add_patch(mpatches.Rectangle(
            (cols_x[9] + 0.02, y + row_h / 2 - 0.011), 0.022, 0.022,
            transform=ax.transAxes, facecolor="white", edgecolor="#9ca3af"))
        y -= row_h

    # 底部摘要
    ax.text(0.02, 0.05, "摘要：高 7 条 · 中 12 条 · 低 38 条    复核人：李干事    确认时间：2026-08-25 14:32",
            transform=ax.transAxes, fontsize=9, color="#6b7280")
    ax.text(0.02, 0.025, "（示意图：实际看板请运行 python -m field_qc_check.web.app 并访问 /runs/{id}）",
            transform=ax.transAxes, fontsize=8, color="#9ca3af", style="italic")

    plt.savefig(OUT, dpi=120, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return OUT


if __name__ == "__main__":
    out = render()
    print(f"saved: {out}")
