"""sha256 哈希工具 —— 复用 ``utils.canonical``。

两个层级的入口：

- ``compute_hash(canonical_str: str)`` —— **低层**，接受已 canonical 化的字符串；
- ``compute_problem_hash(obj)`` —— **高层**，先 canonical 再哈希。

两者均返回 hex digest（64 字符小写）。

DSL ``Problem.problem_hash()``、ledger ``save_run`` 落盘时的
``problem_hash`` 字段、HTTP 响应 ``X-Problem-Hash`` 等统一走
``compute_problem_hash``，保证**同一个 Problem 在任意上下文都得到
同一个 hash**（幂等键）。
"""

from __future__ import annotations

import hashlib
from typing import Any

from field_qc_check.utils.canonical import canonical_json


_HASH_ALGO = "sha256"


def compute_hash(canonical_str: str) -> str:
    """``sha256(canonical_str.encode("utf-8")).hexdigest()``。

    输入须已是 deterministic JSON 字符串；其他字符串亦接受但稳定性由调用方保证。
    """

    if not isinstance(canonical_str, str):
        raise TypeError(f"compute_hash 期望 str，得到 {type(canonical_str).__name__}")
    return hashlib.new(_HASH_ALGO, canonical_str.encode("utf-8")).hexdigest()


def compute_problem_hash(obj: Any) -> str:
    """``sha256(canonical_json(obj))``。任意对象 → sha256 hex。

    等价于：

        compute_hash(canonical_json(obj))

    但只走一次 ``_for_hash``，避免双次归一。
    """

    return compute_hash(canonical_json(obj))


__all__ = ["compute_hash", "compute_problem_hash"]
