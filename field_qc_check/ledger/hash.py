"""ledger 复用哈希工具（re-export 自 ``field_qc_check.utils``）。

- ``canonical_json(obj)`` —— 确定性序列化（键排序 / 紧凑分隔 / UTF-8），
  实现见 ``utils.canonical``；
- ``compute_problem_hash(obj)`` —— ``sha256(canonical_json(obj))`` 的 hex digest，
  供 ledger、DSL、HTTP 响应共用同一个幂等键。

实现统一来自 ``field_qc_check.utils``；本模块仅作薄 re-export 层，
保留旧 ``from field_qc_check.ledger.hash import canonical_json`` 的调用面。
"""

from __future__ import annotations

from typing import Any

from field_qc_check.utils.canonical import canonical_json
from field_qc_check.utils.hash import compute_problem_hash


__all__ = ["canonical_json", "compute_problem_hash"]
