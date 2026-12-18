"""MCP 提案 JSON 字段的共享读取与完整性口径。"""
from __future__ import annotations

from typing import Any, Optional

CORRUPT_PROPOSAL_MESSAGE = "提案操作或依赖数据已损坏，请重新提交"

_V1_ACTIONS = frozenset({"create_voucher", "update_voucher", "delete_voucher"})


def object_of(value: Any) -> dict[str, Any]:
    """该是对象的地方若不是对象，一律按空对象处理。"""
    return dict(value) if isinstance(value, dict) else {}


def optional_object_of(value: Any) -> Optional[dict[str, Any]]:
    """可空对象字段若不是对象，一律按 null 处理。"""
    return dict(value) if isinstance(value, dict) else None


def object_list_of(value: Any) -> list[dict[str, Any]]:
    """对象数组只保留对象项，标量和数组外值按空列表处理。"""
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]


def object_count_of(value: Any) -> int:
    """只数对象数组里的对象项，供列表摘要避免复制整份大载荷。"""
    if not isinstance(value, list):
        return 0
    return sum(1 for item in value if isinstance(item, dict))


def text_list_of(value: Any) -> list[str]:
    """文本数组只保留文字项。"""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def int_or_none(value: Any) -> Optional[int]:
    """编号字段读成整数；布尔、容器和不可转换值按缺失处理。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _period_map_ok(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    for key, info in value.items():
        if int_or_none(key) is None or not isinstance(info, dict):
            return False
        if "ord" in info and int_or_none(info.get("ord")) is None:
            return False
    return True


def _period_list_ok(value: Any) -> bool:
    if not isinstance(value, list):
        return False
    for item in value:
        if not isinstance(item, dict) \
                or int_or_none(item.get("id")) is None:
            return False
        if "code" in item and not isinstance(item.get("code"), str):
            return False
        if "ord" in item and int_or_none(item.get("ord")) is None:
            return False
    return True


def _int_list_ok(value: Any) -> bool:
    return isinstance(value, list) and all(
        int_or_none(item) is not None for item in value)


def _text_list_ok(value: Any) -> bool:
    return isinstance(value, list) and all(
        isinstance(item, str) for item in value)


def _dependency_maps_problem(dependencies: dict) -> Optional[str]:
    if "order_warnings" in dependencies \
            and not _text_list_ok(dependencies["order_warnings"]):
        return CORRUPT_PROPOSAL_MESSAGE
    if "periods" in dependencies \
            and not _period_map_ok(dependencies["periods"]):
        return CORRUPT_PROPOSAL_MESSAGE
    for key in ("subjects", "vouchers"):
        value = dependencies.get(key)
        if value is None:
            continue
        if not isinstance(value, dict) \
                or any(int_or_none(item_key) is None
                       or not isinstance(info, dict)
                       for item_key, info in value.items()):
            return CORRUPT_PROPOSAL_MESSAGE
    return None


def operation_views_of(value: Any) -> list[dict[str, Any]]:
    """把冻结动作收口成审核页只读的稳定形状。"""
    views = []
    for op in object_list_of(value):
        action = op.get("action")
        voucher_id = op.get("voucher_id")
        views.append({
            "action": action if isinstance(action, str) else None,
            "voucher_id": (
                voucher_id
                if not isinstance(voucher_id, bool)
                and isinstance(voucher_id, (int, str))
                else None
            ),
            "before": optional_object_of(op.get("before")),
            "after": optional_object_of(op.get("after")),
            "impact": optional_object_of(op.get("impact")),
        })
    return views


def proposal_payload_problem(row: Any) -> Optional[str]:
    """确认前检查冻结载荷是否仍是可安全消费的结构。

    返回人话原因；``None`` 表示可以继续做依赖复验。这里不比对业务内容，
    只拒绝那些会让锁依赖、重验或执行器按错误类型解包的损坏结构。
    """
    operations = getattr(row, "operations", [])
    dependencies = getattr(row, "dependencies", {})
    if not isinstance(operations, list) or any(
            not isinstance(op, dict) for op in operations):
        return CORRUPT_PROPOSAL_MESSAGE
    if not isinstance(dependencies, dict):
        return CORRUPT_PROPOSAL_MESSAGE
    problem = _dependency_maps_problem(dependencies)
    if problem:
        return problem
    if int(getattr(row, "format_version", 0) or 0) >= 2:
        return _v2_payload_problem(operations, dependencies)
    return _v1_payload_problem(operations, dependencies)


def _v1_payload_problem(
        operations: list[dict], dependencies: dict) -> Optional[str]:
    if "scope" in dependencies:
        scope = dependencies["scope"]
        if not isinstance(scope, dict):
            return CORRUPT_PROPOSAL_MESSAGE
        if "periods" in scope and not _period_list_ok(scope["periods"]):
            return CORRUPT_PROPOSAL_MESSAGE
        if "years" in scope and not _int_list_ok(scope["years"]):
            return CORRUPT_PROPOSAL_MESSAGE
        if "year" in scope and int_or_none(scope["year"]) is None:
            return CORRUPT_PROPOSAL_MESSAGE
    if "period" in dependencies:
        period = dependencies["period"]
        if not isinstance(period, dict):
            return CORRUPT_PROPOSAL_MESSAGE
        if "id" in period and int_or_none(period["id"]) is None:
            return CORRUPT_PROPOSAL_MESSAGE
        if "code" in period and not isinstance(period["code"], str):
            return CORRUPT_PROPOSAL_MESSAGE

    subjects = dependencies.get("subjects")
    if subjects is not None:
        for info in subjects.values():
            if "code" in info and not isinstance(info["code"], str):
                return CORRUPT_PROPOSAL_MESSAGE
            if "name" in info and not isinstance(info["name"], str):
                return CORRUPT_PROPOSAL_MESSAGE
            if "year" in info and int_or_none(info["year"]) is None:
                return CORRUPT_PROPOSAL_MESSAGE

    for op in operations:
        action = op.get("action")
        if action not in _V1_ACTIONS:
            return CORRUPT_PROPOSAL_MESSAGE
        expected_version = op.get("expected_version")
        if expected_version is not None \
                and not isinstance(expected_version, str):
            return CORRUPT_PROPOSAL_MESSAGE
        if action in ("update_voucher", "delete_voucher") \
                and int_or_none(op.get("voucher_id")) is None:
            return CORRUPT_PROPOSAL_MESSAGE
        for key in ("period_id", "source_period_id"):
            if op.get(key) is not None and int_or_none(op.get(key)) is None:
                return CORRUPT_PROPOSAL_MESSAGE
        before = op.get("before")
        if before is not None and not isinstance(before, dict):
            return CORRUPT_PROPOSAL_MESSAGE

        if action == "delete_voucher":
            if not isinstance(before, dict):
                return CORRUPT_PROPOSAL_MESSAGE
            for key in ("released_invoice_record_ids",
                        "released_bank_statement_row_ids"):
                ids = op.get(key)
                if ids is None:
                    continue
                if not isinstance(ids, list) \
                        or any(int_or_none(item) is None for item in ids):
                    return CORRUPT_PROPOSAL_MESSAGE
            continue

        after = op.get("after")
        if not isinstance(after, dict):
            return CORRUPT_PROPOSAL_MESSAGE
        if not isinstance(after.get("voucher_date"), str):
            return CORRUPT_PROPOSAL_MESSAGE
        entries = after.get("entries")
        if not isinstance(entries, list):
            return CORRUPT_PROPOSAL_MESSAGE
        for entry in entries:
            if not isinstance(entry, dict):
                return CORRUPT_PROPOSAL_MESSAGE
            if int_or_none(entry.get("subject_id")) is None:
                return CORRUPT_PROPOSAL_MESSAGE
            if entry.get("direction") not in ("DEBIT", "CREDIT"):
                return CORRUPT_PROPOSAL_MESSAGE
            if not isinstance(entry.get("amount"), str):
                return CORRUPT_PROPOSAL_MESSAGE
            summary = entry.get("summary")
            if summary is not None and not isinstance(summary, str):
                return CORRUPT_PROPOSAL_MESSAGE
            aux_ref = entry.get("aux_ref")
            if aux_ref is not None and not isinstance(aux_ref, dict):
                return CORRUPT_PROPOSAL_MESSAGE
        remark = after.get("remark")
        if remark is not None and not isinstance(remark, str):
            return CORRUPT_PROPOSAL_MESSAGE
        attachments = after.get("attachments")
        if attachments is not None and int_or_none(attachments) is None:
            return CORRUPT_PROPOSAL_MESSAGE
    return None


def _v2_payload_problem(
        operations: list[dict], dependencies: dict) -> Optional[str]:
    subjects = dependencies.get("subjects")
    if subjects is not None:
        for info in subjects.values():
            if "snapshot" in info and not isinstance(info["snapshot"], dict):
                return CORRUPT_PROPOSAL_MESSAGE
            for key in ("code_blockers", "code_lock_reasons",
                        "delete_blockers"):
                if key in info and not _text_list_ok(info[key]):
                    return CORRUPT_PROPOSAL_MESSAGE
            if "nonzero_balance_subject_ids" in info \
                    and not _int_list_ok(
                        info["nonzero_balance_subject_ids"]):
                return CORRUPT_PROPOSAL_MESSAGE
    subject_years = dependencies.get("subject_years")
    if subject_years is not None:
        if not _int_list_ok(subject_years):
            return CORRUPT_PROPOSAL_MESSAGE
    if "request" in dependencies \
            and not isinstance(dependencies["request"], dict):
        return CORRUPT_PROPOSAL_MESSAGE

    for op in operations:
        if not isinstance(op.get("action"), str):
            return CORRUPT_PROPOSAL_MESSAGE
        for key in ("before", "after"):
            value = op.get(key)
            if value is not None and not isinstance(value, dict):
                return CORRUPT_PROPOSAL_MESSAGE
        for key in ("voucher_id", "period_id", "source_period_id"):
            if op.get(key) is not None and int_or_none(op.get(key)) is None:
                return CORRUPT_PROPOSAL_MESSAGE
    return None
