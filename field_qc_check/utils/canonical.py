"""确定性 JSON 序列化 —— DSL / ledger / HTTP 响应共用。

``canonical_json(obj)`` 把任意 Python 对象（dataclass、dict、list、tuple、
set、scalar 等）归一为**键顺序无关、Unicode 稳定、紧凑分隔**的 JSON 字符串。
供：

- ``utils.hash.compute_problem_hash`` 哈希；
- ``ledger.store.RunRecord.canonical`` 落盘对比；
- ``HTTP /solve /runs/{id}`` 响应体 deterministic 化（便于前端缓存 / ETag）。

注：与旧 ``dsl.problem.canonical_json`` / ``ledger.hash.canonical_json`` 等价；
    自 task 15 起统一到本模块，旧入口改为 re-export 以保留向后兼容。
"""

from __future__ import annotations

import json
from typing import Any


# 公开默认参数，方便测试 / 外部显式覆盖
_DEFAULT_SEPARATORS = (",", ":")
_DEFAULT_ENCODING = "utf-8"


def _for_hash(obj: Any) -> Any:
    """把 dataclass / 自定义对象递归归一为纯 Python 基本类型。

    处理：

    - ``to_dict()`` 方法优先（业务自定义契约）；
    - ``__dict__`` 兜底（普通对象；过滤掉 ``_`` 前缀的私有属性）；
    - ``dict`` 递归；键值对逐项归一；
    - ``list`` / ``tuple`` 递归；
    - ``set`` / ``frozenset`` 排序后递归（保证确定性）；
    - ``None`` / bool / int / float / str 原样返回。

    不抛异常 —— 任何无法归一的对象走 ``str()`` 兜底，保证序列化不崩。
    """

    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, dict):
        return {str(k): _for_hash(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_for_hash(v) for v in obj]
    if isinstance(obj, (set, frozenset)):
        return sorted(_for_hash(v) for v in obj)
    # dataclass / 自定义对象
    to_dict = getattr(obj, "to_dict", None)
    if callable(to_dict):
        try:
            return _for_hash(to_dict())
        except Exception:
            pass
    dunder_dict = getattr(obj, "__dict__", None)
    if isinstance(dunder_dict, dict) and dunder_dict:
        return {
            k: _for_hash(v)
            for k, v in dunder_dict.items()
            if not k.startswith("_")
        }
    return str(obj)


def _default(obj: Any) -> Any:
    """``json.dumps`` 的 ``default`` 回调：兜底走 ``str()``。"""

    return str(obj)


def canonical_json(obj: Any) -> str:
    """把任意对象序列化为确定性 JSON 字符串。

    规则：

    - ``sort_keys=True``（键顺序无关）；
    - ``ensure_ascii=False``（Unicode 稳定，保留中文）；
    - ``separators=(",", ":")``（紧凑，便于响应体 / ETag）；
    - ``default=_default``（兜底 ``str()``）。

    返回 ``str``，调用方可按需 ``.encode("utf-8")``。
    """

    return json.dumps(
        _for_hash(obj),
        sort_keys=True,
        ensure_ascii=False,
        separators=_DEFAULT_SEPARATORS,
        default=_default,
    )
