"""运行时依赖的安全下界。

这两条是**安全修复**，不是普通升级：重新生成 lock 时若解析窗口或镜像源
把版本带回去，漏洞就静默复活了。把下界钉在用例里，比只写在注释里可靠。
"""
from pathlib import Path

from packaging.version import Version

BACKEND = Path(__file__).resolve().parents[1]

#: 包名 → 不允许低于的版本。
FLOORS = {
    "certifi": Version("2026.10.19"),          # GHSA-6q48-6c7w-9gw2
    "opentelemetry-api": Version("1.45.2"),    # GHSA-mf5v-w3w3-f6cg
}


def _locked(name: str, filename: str) -> Version:
    for line in (BACKEND / filename).read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}=="):
            return Version(line.split("==", 1)[1].split()[0].rstrip("\\"))
    raise AssertionError(f"{filename} 里没有 {name}")


def test_locks_are_not_below_security_floors():
    for filename in ("requirements.lock", "requirements-dev.lock"):
        for name, floor in FLOORS.items():
            assert _locked(name, filename) >= floor, (
                f"{filename} 的 {name} 低于安全下界 {floor}："
                f"{_locked(name, filename)}")


def test_runtime_requirements_declares_floors():
    text = (BACKEND / "requirements.txt").read_text(encoding="utf-8")
    for name, floor in FLOORS.items():
        assert f"{name}>={floor}" in text, (
            f"requirements.txt 缺少 {name}>={floor} —— "
            "下次重新生成 lock 时会把安全版本回滚")
