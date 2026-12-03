"""夜班一轮的**行为快照**（仿 tests/gate_snapshot.json 的冻结思路）。

为什么要冻结：评审 2026-12-03 指出夜班核心循环（_night_inner 984 行的 try）几乎
没有直接覆盖。特性化测试（test_night_char.py）钉住的是**结果**，
快照钉住的是**过程形状**——事件序列、报告小节、结果字段集。
以后拆主循环（I3 剩余部分）时，形状变了就得在这里显式认账，不能悄悄漂。

快照文件：tests/night_snapshot.json（入库；改它等于声明「行为有意变了」，
必须在 commit message 里写清为什么）。
"""
from __future__ import annotations

import json
from pathlib import Path

from core import company, ollama, remote

SNAP_PATH = Path(__file__).resolve().parent / "night_snapshot.json"

REQ = """需求：做一个计数器 CLI 模块。

1) cli_core.py：计数核心模块
   - count(start: int) -> int：返回 start + 2 的结果

示例（必须满足）：
count(1) == 3
count(5) == 7
"""

RIGHT = "def count(start: int) -> int:\n    return start + 2\n"


def _edits(body: str) -> str:
    return "```json\n" + json.dumps({"edits": [{"symbol": "count", "code": body}]}) + "\n```"


def run_once() -> tuple[dict, dict, list[str]]:
    """跑一轮夜班，返回 (结果字段摘要, 报告小节, 事件类型序列)。"""
    events: list[str] = []

    def fake_complete(prompt="", **kw):
        events.append(str(kw.get("node_id") or "remote"))
        return {"ok": True, "answer": "", "usage": {}}

    def fake_chat(messages, model, **kw):
        events.append("implement")
        return {"text": _edits(RIGHT)}

    r1, r2 = remote.complete, ollama.chat
    remote.complete, ollama.chat = fake_complete, fake_chat  # type: ignore[assignment]
    try:
        ws = Path(__file__).resolve().parent / "_night_snapshot_ws"
        import shutil
        import tempfile
        ws = Path(tempfile.mkdtemp(prefix="night-snap-"))
        res = company.night(ws, REQ, "deepseek-chat", use_remote=True, max_rounds=1,
                            emit=lambda k, p=None: events.append(f"emit:{k}"))
        delivery = (ws / "DELIVERY.md")
        sections: list[str] = []
        if delivery.is_file():
            for ln in delivery.read_text(encoding="utf-8").splitlines():
                s = ln.strip()
                if s.startswith("## ") or s.startswith("# "):
                    sections.append(s.lstrip("# ").strip())
        summary = {
            "result_fields": sorted(res.__dict__.keys()),
            "ok": bool(res.ok),
            "verified": int(res.verified),
            "total": int(res.total),
            "rounds": len(res.rounds),
            "reason": str(res.reason),
            "delivery_exists": delivery.is_file(),
        }
        return summary, {"sections": sections}, events
    finally:
        remote.complete, ollama.chat = r1, r2  # type: ignore[assignment]


def current_snapshot() -> dict:
    summary, report, events = run_once()
    return {
        "result": summary,
        "report": report,
        "event_types": sorted(set(events)),
        "event_order_first_12": events[:12],
    }


def test_night_behavior_snapshot_matches() -> None:
    snap = current_snapshot()
    if not SNAP_PATH.exists():
        # 首次生成：写盘并提示（不改断言，生成后重跑即生效）
        SNAP_PATH.write_text(json.dumps(snap, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        return
    frozen = json.loads(SNAP_PATH.read_text(encoding="utf-8"))
    for key in ("result", "report", "event_types", "event_order_first_12"):
        assert snap[key] == frozen.get(key), (
            f"夜班行为快照漂移（{key}）：\n"
            f"  现状: {json.dumps(snap[key], ensure_ascii=False)[:400]}\n"
            f"  冻结: {json.dumps(frozen.get(key), ensure_ascii=False)[:400]}\n"
            f"  —— 若是有意改变行为，请更新 tests/night_snapshot.json 并在 commit 里写清理由。"
        )
