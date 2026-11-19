"""客户端参数形状兼容：剥掉通道层多包的 ``{"item": X}``。

**为什么需要。** 有的 MCP 客户端（Codex 桌面版，2026-11-19 实测）发送工具
参数时，对**没有类型约束的嵌套属性**（schema 里只有
``additionalProperties: true`` 的 ``operations[]`` 里的字段）会统一再包一层：

* ``entries: [{...}, {...}]`` ⇒ 服务端收到 ``{"item": [{...}, {...}]}``；
* 单元素数组还会先被压成标量 ⇒ ``{"item": 999999}``；
* agent 自己写成 ``{"item": [...]}`` 时服务端收到 ``{"item": {"item": [...]}}``
  —— 说明**任意**值都会被包，写什么都多一层。

服务端模型要求这些字段是纯数组，收到 dict 就报
``Input should be a valid list``。顶层数组（``operations`` 本身、``subject_ids``
等）不受影响：客户端知道它们是数组，会按元素展开。

**只在声明为数组的字段上剥**（不递归整个载荷）：递归剥会把业务数据里恰好
叫 ``item`` 的键一起改掉，而那个键在列表字段上不可能是合法值。

**加字段时别忘了。** ``operations[]`` 的 schema 是 ``additionalProperties:
true`` 的自由对象，客户端对**里面每一个**数组/对象值都会包 —— 以后新增
嵌套字段（数组用 ``BeforeValidator(unwrap_item_list)``，对象用
``unwrap_item`` 再判类型）也要挂上，否则那个字段一上就被拒，或者更糟：
像 ``style`` 那样被当成正常对象静默写进库。

**为什么不干脆把 ``operations`` 的 schema 声明精确**（pydantic 模型进函数
签名，客户端就知道哪个是数组、自然不再包）：那样入参校验会前移到 MCP SDK
那一层，校验失败抛的是 ``ToolError("Error executing tool ...")`` ——
一段纯文本，**绕过** ``errors.to_mcp_error`` 的结构化回执（``caliber`` /
``notes`` / ``error.code`` 全没了），而这套结构化回执正是 agent 能自我
修正的前提。宁可在这 4 个字段上剥一层，也不换掉错误契约。
"""
from __future__ import annotations

from typing import Any


def unwrap_item(value: Any) -> Any:
    """剥掉 ``{"item": X}`` 这一层；不是这个形状就原样返回。

    **循环剥，直到形状不是那样为止。** agent 看到报错里回显的
    ``input_value={'item': ...}`` 后会照抄回去，通道再包一层 —— 服务端收到
    ``{"item": {"item": [...]}}``。只剥一层的话，剩下的 ``{"item": ...}``
    会被当成一个正常的分录/样式对象，报错更难懂、样式还会被静默写进库。
    """
    while isinstance(value, dict) and len(value) == 1 and "item" in value:
        value = value["item"]
    return value


def unwrap_item_list(value: Any) -> Any:
    """剥 ``{"item": X}``，并把被压成标量的单元素数组还原成 ``[X]``。"""
    value = unwrap_item(value)
    if value is None or isinstance(value, list):
        return value
    return [value]


__all__ = ["unwrap_item", "unwrap_item_list"]
