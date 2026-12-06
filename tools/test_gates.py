"""四个文档闸门自己的回归用例：证明它们**真的拦得住**。

闸门最常见的死法不是报假警，是**有一天开始不报了** —— 检查条件写松了、
路径写错了、异常被吞了，正好看不出来。所以每个闸门都要有一条「塞一条违规进去，
它必须变红」的用例。

这些用例要能在 CI 里跑：`python3 -m pytest tools/test_gates.py`。
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent


def _load(name: str):
    # 脚本文件名用连字符（跟仓库里其它 tools 一致），模块名用下划线
    path = TOOLS / f"{name.replace('_', '-')}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """一个最小 git 仓库，够这几个闸门跑。"""
    r = tmp_path / "repo"
    (r / "docs").mkdir(parents=True)
    (r / "backend" / "app" / "reports").mkdir(parents=True)
    (r / "deploy").mkdir()
    (r / "docs" / "a.md").write_text("# a\n指向 docs/b.md\n", encoding="utf-8")
    (r / "docs" / "b.md").write_text("# b\n指向 docs/a.md\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=r, check=True)
    subprocess.run(["git", "add", "-A"], cwd=r, check=True)
    return r


# ------------------------------------------------------------------ 发布流水格式

def test_发布流水缺项要拦(tmp_path: Path):
    mod = _load("check_release_log")
    log = tmp_path / "release-log.md"
    log.write_text("# 流水\n\n## 2026-01-01 · 某次发布\n\n上了一些东西。\n", encoding="utf-8")
    mod.LOG = log
    assert mod.main() == 1, "缺 commit / 闸门 / 已知问题的条目必须拦下来"


def test_发布流水齐全要放行(tmp_path: Path):
    mod = _load("check_release_log")
    log = tmp_path / "release-log.md"
    log.write_text(
        "# 流水\n\n## 2026-01-01 · 某次发布 `abc1234`\n\n"
        "### 闸门\n\n跑了一条。\n\n### 已知问题 / 待办\n\n没有。\n",
        encoding="utf-8")
    mod.LOG = log
    assert mod.main() == 0


# ------------------------------------------------------------------ 孤儿文档

def test_孤儿文档要拦(repo: Path, monkeypatch):
    mod = _load("check_doc_orphans")
    (repo / "docs" / "c.md").write_text("# c\n没人引用我\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    monkeypatch.setattr(mod, "ROOT", repo)
    monkeypatch.setattr(mod, "ALLOW", set())
    assert mod.main() == 1, "没人引用的文档必须被拦下来"


def test_都被引用就放行(repo: Path, monkeypatch):
    mod = _load("check_doc_orphans")
    monkeypatch.setattr(mod, "ROOT", repo)
    monkeypatch.setattr(mod, "ALLOW", set())
    assert mod.main() == 0


# ------------------------------------------------------------------ action pin

def test_可变标签要拦(tmp_path: Path, monkeypatch):
    mod = _load("check_workflow_pins")
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text(
        "jobs:\n  a:\n    steps:\n      - uses: actions/checkout@v4\n", encoding="utf-8")
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    assert mod.main() == 1, "@v4 是可变引用，必须拦下来"


def test_钉到_sha_就放行(tmp_path: Path, monkeypatch):
    mod = _load("check_workflow_pins")
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text(
        "jobs:\n  a:\n    steps:\n      - uses: actions/checkout@"
        "11d5960a326750d5838078e36cf38b85af677262\n", encoding="utf-8")
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    assert mod.main() == 0


# ------------------------------------------------------------------ 禁用写法

def test_报表引擎里的_eval要拦(repo: Path, monkeypatch):
    mod = _load("check_forbidden")
    (repo / "backend" / "app" / "reports" / "f.py").write_text(
        "def f(x):\n    return eval(x)\n", encoding="utf-8")
    monkeypatch.setattr(mod, "ROOT", repo)
    assert mod.main() == 1, "报表公式引擎里出现 eval 必须拦下来"


def test_注释里提到_eval不算(repo: Path, monkeypatch):
    """只判真正的调用 —— 文档字符串里提到 eval( 不该误报。"""
    mod = _load("check_forbidden")
    (repo / "backend" / "app" / "reports" / "f.py").write_text(
        '"""这里解释为什么不用 eval()。"""\n\n\ndef f(x):\n    return x\n',
        encoding="utf-8")
    monkeypatch.setattr(mod, "ROOT", repo)
    assert mod.main() == 0


def test_nginx_restart要拦(repo: Path, monkeypatch):
    mod = _load("check_forbidden")
    (repo / "deploy" / "x.sh").write_text(
        "#!/bin/sh\nsystemctl restart nginx\n", encoding="utf-8")
    monkeypatch.setattr(mod, "ROOT", repo)
    assert mod.main() == 1


def test_nginx_reload_放行(repo: Path, monkeypatch):
    mod = _load("check_forbidden")
    (repo / "deploy" / "x.sh").write_text(
        "#!/bin/sh\nnginx -t && systemctl reload nginx\n", encoding="utf-8")
    monkeypatch.setattr(mod, "ROOT", repo)
    assert mod.main() == 0


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
