"""共享卡工作台模型的**逐字等价**对照（只读）。

把同一张卡的工作台模型在「改动前」与「改动后」两份插件代码上各算一遍，
比它们的 JSON 是否**逐字相同** —— 优化不能改数。

用法（生产机）::

    python3 sharedcard_model_diff.py <插件A目录> <插件B目录> <card_id> <user_id>

两份插件目录各自要能直接装载（``plugin.json`` + ``contributes.backend_entry``）。

**只读**：全程只调 GET 语义的取数函数，``ctx.data`` 只用于读。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys

BACKEND_ROOT = os.environ.get("CWQ_BACKEND_ROOT", "/www/wwwroot/acct.xins.live/backend")
os.chdir(BACKEND_ROOT)
sys.path.insert(0, BACKEND_ROOT)

from app.plugins import public_api  # noqa: E402


class _StubRegistrar:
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


def _load(directory: str):
    manifest = json.load(open(os.path.join(directory, "plugin.json"), encoding="utf-8"))
    entry = os.path.join(directory, manifest["contributes"]["backend_entry"])
    spec = importlib.util.spec_from_file_location("cwq_diff_plugin_main", entry)
    module = importlib.util.module_from_spec(spec)
    sys.modules["cwq_diff_plugin_main"] = module
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return manifest, module


def _model(directory: str, card_id: int, user_id: int):
    manifest, plugin = _load(directory)
    public_api.current_principal.set((manifest["id"], user_id, None))
    ctx = public_api.context_for(manifest, plugin=True)
    registrar = _StubRegistrar()
    plugin.register(registrar, ctx)
    key = "GET /cards/{card_id}/workspace"
    if key not in registrar.routes:
        raise SystemExit(f"这份插件没有 {key} 路由")
    with public_api.principal_scope():
        model = registrar.routes[key](card_id)
    return model


def main() -> int:
    dir_a, dir_b = sys.argv[1], sys.argv[2]
    card_id = int(sys.argv[3]) if len(sys.argv) > 3 else 3
    user_id = int(sys.argv[4]) if len(sys.argv) > 4 else 1

    model_a = _model(dir_a, card_id, user_id)
    model_b = _model(dir_b, card_id, user_id)
    # ``captured_at`` 是取数时刻 —— 两边必然差几秒，比它没有意义。
    for model in (model_a, model_b):
        model.pop("captured_at", None)
    text_a = json.dumps(model_a, ensure_ascii=False, sort_keys=True, default=str)
    text_b = json.dumps(model_b, ensure_ascii=False, sort_keys=True, default=str)
    digest_a = hashlib.sha256(text_a.encode("utf-8")).hexdigest()
    digest_b = hashlib.sha256(text_b.encode("utf-8")).hexdigest()
    print(f"A {dir_a}\n  sha256 {digest_a}  {len(text_a)} 字符")
    print(f"B {dir_b}\n  sha256 {digest_b}  {len(text_b)} 字符")
    if digest_a == digest_b:
        print("\n两边的模型**逐字相同** ✓")
        return 0
    print("\n两边不同 ✗ —— 逐个顶层键看差在哪：")
    for key in sorted(set(model_a) | set(model_b)):
        left = json.dumps(model_a.get(key), ensure_ascii=False, sort_keys=True, default=str)
        right = json.dumps(model_b.get(key), ensure_ascii=False, sort_keys=True, default=str)
        if left != right:
            print(f"  差异键：{key}（A {len(left)} 字符 / B {len(right)} 字符）")
            with open(f"/tmp/diff_a_{key}.json", "w", encoding="utf-8") as fh:
                fh.write(left)
            with open(f"/tmp/diff_b_{key}.json", "w", encoding="utf-8") as fh:
                fh.write(right)
            print(f"    已分别写到 /tmp/diff_a_{key}.json 与 /tmp/diff_b_{key}.json")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
