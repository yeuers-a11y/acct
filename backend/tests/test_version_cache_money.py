"""带版本的接口缓存不能把精确金额经 float 再写进响应。"""
from __future__ import annotations

import json
from decimal import Decimal

from app.core.version_cache import dump_json_bytes


def test_响应缓存中的金额保持十进制文本():
    amount = Decimal("9007199254740993.12")

    encoded = dump_json_bytes({"amount": amount})

    assert json.loads(encoded) == {"amount": "9007199254740993.12"}
