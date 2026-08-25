"""通用工具：canonical JSON 序列化 + 哈希。

本模块为 DSL（声明式 Problem）、ledger（append-only 落盘）、HTTP 响应
共用底层工具。**主路径**为：

    dataclass / dict / 任意对象
        → ``utils.canonical.canonical_json(obj)``（确定性 JSON 字符串）
        → ``utils.hash.compute_hash(s)``（sha256 hex digest）

幂等性保证：

- 键顺序无关（``sort_keys=True``）；
- Unicode 稳定（``ensure_ascii=False``）；
- 紧凑分隔（``separators=(",", ":")``），便于嵌入响应体；
- dataclass / 类对象先经 ``_for_hash`` 归一为纯 dict，再序列化。

参考来源（仅作模式证据，禁写 README）：
- ``scripts/make_docs.py`` 的 ``canonical`` 表示（确定性序列化）。
"""
