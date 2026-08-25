"""CLI 入口包。

五子命令：``solve / list / show / confirm / export``，对应 spec §3
"四端点 + 一键 demo" 闭环。
"""

from field_qc_check.cli.main import app

__all__ = ["app"]
