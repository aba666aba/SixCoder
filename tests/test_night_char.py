"""夜班主路径（company.night → _night_inner）的特性化测试。

对应本地自检网 checks/check_night_char.py（checks/ 不入库，这里给 CI 一份自包含版）。
原则：**不判断对错，只钉现状** —— 将来有意改行为时，改断言的人必须在 commit message
里说明为什么。

替身：remote.complete / ollama.chat 全进程内假体（[plan] 空 = 回落模块契约模式；
[whole:repo] 空 = 回落逐单派工；ollama 通道返回 edits JSON = implement 工作单）。
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from core import company, ollama, remote

REQ = """需求：做一个计数器 CLI 模块。

1) cli_core.py：计数核心模块
   - count(start: int) -> int：返回 start + 2 的结果

示例（必须满足）：
count(1) == 3
count(5) == 7
"""

RIGHT = "def count(start: int) -> int:\n    return start + 2\n"
WRONG = "def count(start: int) -> int:\n    return start + 3\n"


def _edits(body: str) -> str:
    return "```json\n" + json.dumps({"edits": [{"symbol": "count", "code": body}]}) + "\n```"


def run_night(body: str):
    calls: list[dict] = []

    def fake_complete(prompt="", **kw):
        calls.append(("remote", str(kw.get("node_id") or "")))
        return {"ok": True, "answer": "", "usage": {}}

    def fake_chat(messages, model, **kw):
        calls.append(("ollama", "implement"))
        return {"text": _edits(body)}

    r1, r2 = remote.complete, ollama.chat
    remote.complete, ollama.chat = fake_complete, fake_chat  # type: ignore[assignment]
    try:
        ws = Path(tempfile.mkdtemp(prefix="pytest-night-char-"))
        res = company.night(ws, REQ, "deepseek-chat", use_remote=True, max_rounds=1,
                            emit=None)
        return res, ws, calls
    finally:
        remote.complete, ollama.chat = r1, r2  # type: ignore[assignment]


def test_night_writes_working_module_and_delivery() -> None:
    res, ws, _ = run_night(RIGHT)
    assert res.ok is True, res.reason
    assert (res.verified, res.total) == (1, 1), f"{res.verified}/{res.total}"
    core_py = ws / "cli_core.py"
    assert core_py.is_file()
    ns: dict = {}
    exec(compile(core_py.read_text(encoding="utf-8"), "cli_core.py", "exec"), ns)
    assert ns["count"](1) == 3 and ns["count"](5) == 7
    assert (ws / "DELIVERY.md").is_file()          # 异常也不许没有交付物
    assert len(res.rounds) == 1


def test_night_never_claims_unverified_work() -> None:
    """错代码 + 机器判据 → verified 0；报告如实写 0/1 并给出证据行。"""
    res, ws, _ = run_night(WRONG)
    assert res.verified == 0, f"{res.verified}/{res.total}"
    # ok 的语义是「正常收工」，不是「验收通过」——诚实性由 DELIVERY.md 承担
    assert res.ok is True, res.reason
    txt = (ws / "DELIVERY.md").read_text(encoding="utf-8")
    assert "验收通过函数：0/1" in txt
    assert "得到 4" in txt and "应为 3" in txt      # 具体证据，不是一句"没过"


def test_night_channel_surface() -> None:
    """结构钉子：plan / whole:repo / ollama(implement) 三条通道都被走到。"""
    res, _, calls = run_night("def count(start: int) -> int:\n    return start + 2\n")
    assert res.ok is True
    channels = {c for c, _ in calls}
    nodes = {n for _, n in calls}
    assert "remote" in channels and "ollama" in channels
    assert "plan" in nodes and any(n.startswith("whole") for n in nodes)
