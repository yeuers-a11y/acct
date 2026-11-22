#!/usr/bin/env python3
"""共享卡的 **golden 基线**：把插件形态与内化后原生形态的返回体逐字比��。

**为什么要有**：阶段 1 是「把 4,932 行插件代码搬进宿主」。搬的过程中最容易
出的错不是崩，是**算错钱但看着像对的** —— 少一个过滤条件、期间范围差一格、
余额滚错一期。这类错在单测里看不出来，在真实规模上才显形。

所以这里冻结一份**逐字可比**的基线：同一份数据、同一组固定参数，两种实现
各算一遍，返回体必须**逐字相同**。

**怎么比**：
* 每个目标路由抓一份返回体，剔掉「取数时刻」这类必然变的字段；
* 存成 gzip 的 JSON（卡 3 的工作台有 6.8 MB，压完几百 KB）；
* ``--check`` 模式逐字比；不一样就**逐个顶层键**报出差异在哪。

**用法**::

    # 抓基线（插件形态）
    cd backend && CWQ_BACKEND_ROOT="$PWD" ../backend/.venv/bin/python \\
        ../tools/sharedcard_golden.py capture --out tests/golden/sharedcard

    # 改完代码后比对
    cd backend && CWQ_BACKEND_ROOT="$PWD" ../backend/.venv/bin/python \\
        ../tools/sharedcard_golden.py check --out tests/golden/sharedcard
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path

BACKEND_ROOT = os.environ.get("CWQ_BACKEND_ROOT")
if not BACKEND_ROOT:
    _here = os.path.dirname(os.path.abspath(__file__))
    BACKEND_ROOT = os.path.join(os.path.dirname(_here), "backend")
os.chdir(BACKEND_ROOT)
sys.path.insert(0, BACKEND_ROOT)

PLUGIN_DIR = os.path.join(os.path.dirname(BACKEND_ROOT), "plugins", "com.cwq.sharedcard")

#: 抓取时会变的字段 —— 取数时刻、耗时之类。它们不同不代表算错。
VOLATILE_KEYS = {"captured_at"}

#: 要冻结的路由与固定参数。**参数写死** —— 固定输入才有可比性。
#:
#: 卡 3 是最重的一张（2,263 行流水、6,658 条核对记录）；卡 6/9 是另外两张
#: 有成员的卡（挂在账套 30/31 上）。只读路由全在，写路由不进 golden
#: （写会改数据，golden 是「同一份输入算两遍」的比对，不是操作序列）。
TARGETS: list[tuple[str, str, dict]] = [
    ("GET /catalog", "catalog", {}),
    ("GET /cards", "cards", {}),
    ("GET /queue", "queue", {}),
    ("GET /cards/{card_id}", "card_detail", {"card_id": 3}),
    ("GET /cards/{card_id}", "card_detail_6", {"card_id": 6}),
    ("GET /cards/{card_id}", "card_detail_9", {"card_id": 9}),
    ("GET /cards/{card_id}/members", "card3_members", {"card_id": 3}),
    ("GET /cards/{card_id}/statements", "card3_statements", {"card_id": 3}),
    ("GET /cards/{card_id}/statements", "card6_statements", {"card_id": 6}),
    ("GET /cards/{card_id}/balance", "card3_balance", {"card_id": 3}),
    ("GET /cards/{card_id}/workspace", "card3_workspace", {"card_id": 3}),
    ("GET /cards/{card_id}/workspace", "card6_workspace", {"card_id": 6}),
    ("GET /cards/{card_id}/workspace", "card9_workspace", {"card_id": 9}),
    ("GET /cards/{card_id}/fund-line", "card3_fund_line", {"card_id": 3}),
    ("GET /cards/{card_id}/fund-line", "card3_fund_line_2026_08",
     {"card_id": 3, "month": "2026-08"}),
    ("GET /cards/{card_id}/ledger-line", "card3_ledger_line", {"card_id": 3}),
    ("GET /cards/{card_id}/ledger-line", "card3_ledger_line_2026_08",
     {"card_id": 3, "month": "2026-08"}),
    ("GET /cards/{card_id}/voucher-links", "card3_voucher_links", {"card_id": 3}),
    ("GET /cards/{card_id}/voucher-links", "card3_voucher_links_2026_08",
     {"card_id": 3, "month": "2026-08"}),
    ("GET /cards/{card_id}/candidates", "card3_candidates", {"card_id": 3}),
]


class _StubRegistrar:
    """只收集路由，不真挂到 FastAPI 上。"""

    def __init__(self):
        self.routes: dict[str, object] = {}

    def add(self, path, endpoint, methods):
        for method in methods:
            self.routes[f"{method.upper()} {path}"] = endpoint

    def get(self, path, endpoint):
        self.add(path, endpoint, ["GET"])

    def post(self, path, endpoint):
        self.add(path, endpoint, ["POST"])

    def delete(self, path, endpoint):
        self.add(path, endpoint, ["DELETE"])

    def route(self, router, *, namespace=None):
        for route in router.routes:
            self.add(route.path, route.endpoint, route.methods)

    def hook(self, name, handler):
        pass

    def task(self, name, handler):
        pass


def load_plugin(directory: str):
    manifest = json.load(open(os.path.join(directory, "plugin.json"), encoding="utf-8"))
    entry = os.path.join(directory, manifest["contributes"]["backend_entry"])
    spec = importlib.util.spec_from_file_location("cwq_golden_plugin_main", entry)
    module = importlib.util.module_from_spec(spec)
    sys.modules["cwq_golden_plugin_main"] = module
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return manifest, module


def collect(plugin_dir: str, user_id: int):
    """装插件、造能力上下文、把只读路由收齐。"""
    from app.plugins import public_api

    manifest, plugin = load_plugin(plugin_dir)
    public_api.current_principal.set((manifest["id"], user_id, None))
    ctx = public_api.context_for(manifest, plugin=True)
    registrar = _StubRegistrar()
    plugin.register(registrar, ctx)
    return public_api, registrar.routes


def run_target(public_api, routes, route_key: str, params: dict):
    if route_key not in routes:
        raise SystemExit(f"这份实现没有路由 {route_key}")
    with public_api.principal_scope():
        payload = routes[route_key](**params)
    return _strip(payload)


def _strip(value):
    """剔掉必然变的字段。"""
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k not in VOLATILE_KEYS}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


def _text(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)


def _digest(payload) -> str:
    return hashlib.sha256(_text(payload).encode("utf-8")).hexdigest()


def _path(out_dir: Path, name: str) -> Path:
    return out_dir / f"{name}.json.gz"


def _manifest_path(out_dir: Path) -> Path:
    return out_dir / "manifest.json"


def _write(out_dir: Path, name: str, payload) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    raw = _text(payload).encode("utf-8")
    with gzip.open(_path(out_dir, name), "wb", compresslevel=9) as fh:
        fh.write(raw)


def _read(out_dir: Path, name: str):
    path = _path(out_dir, name)
    if not path.exists():
        return None
    with gzip.open(path, "rb") as fh:
        return json.loads(fh.read().decode("utf-8"))


def _write_manifest(out_dir: Path, entries: dict) -> None:
    """只把 **sha256 与字符数** 写进 manifest —— 基线数据本身不入库。

    基线里是生产账套的派生数据（科目名、流水摘要、金额），它只在本机
    dev 库上有意义，不该进版本库。入库的是这份清单：谁动了基线文件，
    sha256 就对不上，一眼能看出来。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "note": "共享卡 golden 基线的摘要。基线数据（*.json.gz）不入库，"
                "由 tools/sharedcard_golden.py capture 在本机生成。",
        "targets": entries,
    }
    _manifest_path(out_dir).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")


def _read_manifest(out_dir: Path) -> dict:
    path = _manifest_path(out_dir)
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("targets") or {}


def capture(out_dir: Path, plugin_dir: str, user_id: int) -> int:
    public_api, routes = collect(plugin_dir, user_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    entries: dict[str, dict] = {}
    for route_key, name, params in TARGETS:
        payload = run_target(public_api, routes, route_key, params)
        _write(out_dir, name, payload)
        text = _text(payload)
        entries[name] = {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                         "chars": len(text)}
        print(f"  {name:32s} {len(text):>9d} 字符  {entries[name]['sha256'][:16]}")
    _write_manifest(out_dir, entries)
    print(f"== 基线已写到 {out_dir}")
    return 0


def check(out_dir: Path, plugin_dir: str, user_id: int) -> int:
    public_api, routes = collect(plugin_dir, user_id)
    manifest = _read_manifest(out_dir)
    bad = 0
    for route_key, name, params in TARGETS:
        baseline = _read(out_dir, name)
        if baseline is None:
            print(f"  {name:32s} ✗ 基线不存在")
            bad += 1
            continue
        # **基线本身有没有被动过**：清单里的 sha256 是入库的那一份凭据。
        recorded = (manifest.get(name) or {}).get("sha256")
        if recorded and recorded != _digest(baseline):
            print(f"  {name:32s} ✗ 基线文件被改过（与清单里的 sha256 对不上）")
            bad += 1
            continue
        payload = run_target(public_api, routes, route_key, params)
        if _text(payload) == _text(baseline):
            print(f"  {name:32s} ✓ 逐字相同")
            continue
        bad += 1
        print(f"  {name:32s} ✗ **不一样**")
        if isinstance(baseline, dict) and isinstance(payload, dict):
            for key in sorted(set(baseline) | set(payload)):
                left = _text(baseline.get(key))
                right = _text(payload.get(key))
                if left != right:
                    print(f"      差异顶层键：{key}"
                          f"（基线 {len(left)} 字符 / 现在 {len(right)} 字符）")
    print("== 全部逐字相同 ✓" if not bad else f"== {bad} 项不一样")
    return 1 if bad else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("capture", "check"):
        p = sub.add_parser(name)
        p.add_argument("--out", required=True, help="基线目录")
        p.add_argument("--plugin-dir", default=PLUGIN_DIR)
        p.add_argument("--user-id", type=int, default=1)
    args = parser.parse_args()
    out_dir = Path(args.out)
    if args.command == "capture":
        return capture(out_dir, args.plugin_dir, args.user_id)
    return check(out_dir, args.plugin_dir, args.user_id)


if __name__ == "__main__":
    raise SystemExit(main())
