"""科目编码规则在前后端使用同一套 1-8 位分段口径。"""
import pytest
from pydantic import ValidationError

from app.accounting.subjects import DEFAULT_CODE_RULE, parse_code_rule
from app.api.schemas import BookEditIn, BookIn


@pytest.mark.parametrize("rule", [
    "4-x-2",
    "4-0-2",
    "4-9-2",
])
def test_parse_code_rule_falls_back_when_any_segment_is_invalid(rule):
    assert parse_code_rule(rule) == DEFAULT_CODE_RULE


@pytest.mark.parametrize("rule", ["0-2-2-2", "4-9-2-2", "4-2-2-2-9"])
def test_book_schemas_reject_widths_frontend_cannot_parse(rule):
    payload = {
        "company_name": "示例公司",
        "name": "示例账套",
        "start_year": 2026,
        "subject_code_rule": rule,
    }
    with pytest.raises(ValidationError):
        BookIn(**payload)
    with pytest.raises(ValidationError):
        BookEditIn(subject_code_rule=rule)


def test_valid_subject_code_rule_still_passes_both_schemas():
    payload = {
        "company_name": "示例公司",
        "name": "示例账套",
        "start_year": 2026,
        "subject_code_rule": "4-3-2-2",
    }
    assert BookIn(**payload).subject_code_rule == "4-3-2-2"
    assert BookEditIn(subject_code_rule="4-3-2-2").subject_code_rule == "4-3-2-2"
