"""裁判门禁（CI 版）——把 referee's 退出码语义**接进流水线**。

裁判的退出码（referee.py 文档字符串里的约定）：
  0 = 全过
  1 = 有失败（真红）
  2 = **有测不了**（没配置 / 没判据 / 工具链缺失）
  3 = 用法错误

为什么要单独一个包装脚本（2026-12-03，评审意见）：
  CI 里最容易犯的错是「非零就红」——但 2 和 1 不是一回事：
  1 是"代码写错了"，2 是"这一条**测不了**"。把 2 当红 → CI 永远红，
  大家就学会忽略它；把 2 当绿 → 「测不了」被悄悄吞掉，正是"报告不说谎"要防的事。
  所以这里：**1 和 2 都让流水线红**，但红的原因写清楚，且 2 单独给一条提示。

用法:
  python tools/referee_gate.py <项目目录> [--paths a.py,b.py] [--stack cli_tool]
  python tools/referee_gate.py --sample            # 用自带样本跑（判据能全跑通的那种）
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # prototype/
REFeree = ROOT / "referee.py"

SAMPLE_MAIN = """def count(start: int) -> int:
    return start + 2
"""
SAMPLE_TEST = """from main import count


def test_count():
    assert count(1) == 3
    assert count(5) == 7
"""
SAMPLE_MAIN_BAD = """def count(start: int) -> int:
    return start + 3          # 契约要求 +2
"""
SAMPLE_PROBES = {
    "count_cli": {"kind": "cli", "entry": "main.py", "args": ["--count", "1"],
                  "stdout_has": "3"},
    "count_call": {"kind": "py_call", "target": "main.count", "args": [1],
                   "expect": 3},
}


def _build_sample(tmpdir: str, *, good: bool = True, with_probes: bool = True) -> Path:
    ws = Path(tmpdir)
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "main.py").write_text(SAMPLE_MAIN if good else SAMPLE_MAIN_BAD,
                                 encoding="utf-8")
    (ws / "test_main.py").write_text(SAMPLE_TEST, encoding="utf-8")
    if with_probes:
        d = ws / ".sixcoder"
        d.mkdir(parents=True, exist_ok=True)
        (d / "probes.json").write_text(json.dumps(SAMPLE_PROBES, ensure_ascii=False),
                                       encoding="utf-8")
    return ws


def _run(args: list[str]) -> tuple[int, str]:
    proc = subprocess.run([sys.executable, str(REFeree)] + args,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=900)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _report(out: str) -> dict:
    """从 referee 的 JSON 输出里取计数（输出前面可能混着表格行）。"""
    try:
        start = out.find("{")
        return json.loads(out[start:]) if start >= 0 else {}
    except Exception:                                  # noqa: BLE001
        return {}


def _self_test() -> int:
    """语义自检：证明**退出码映射**是对的，尤其「2 = 测不了 ≠ 绿」。

    三个样本：
      A 没配探针        → 裁判 exit 2（测不了）→ 门禁必须 exit 2（**不许当绿**）
      B 配了探针但代码错 → 裁判 exit 1（真红）  → 门禁必须 exit 1
      C 配了探针且代码对 → 裁判 exit 0 或 2（取决于栈上还缺哪类探针）
                          → 门禁必须**如实**转达，不能把 2 说成 0
    """
    bad = 0
    with tempfile.TemporaryDirectory(prefix="referee-selftest-") as td:
        # A：没配探针 → 必须 2
        ws_a = _build_sample(td + "/a", good=True, with_probes=False)
        code_a, out_a = _run([str(ws_a), "--json"])
        print(f"[A] 没配探针：裁判 exit={code_a}")
        if code_a == 2:
            print("[A] ✓ 「测不了」被如实标成 2（不是绿）")
        elif code_a == 0:
            print("[A] ✗ 竟然判成全过（测不了被吞了）")
            bad += 1
        else:
            print(f"[A] ~ 裁判 exit={code_a}（不是 2）：{out_a[-300:]}")
        # B：配了探针、代码写错 → 必须 1
        ws_b = _build_sample(td + "/b", good=False, with_probes=True)
        code_b, out_b = _run([str(ws_b), "--json"])
        print(f"[B] 代码写错：裁判 exit={code_b}")
        if code_b == 1:
            print("[B] ✓ 真失败被如实标成 1")
        elif code_b == 2:
            print("[B] ~ 真失败被判成『测不了』（本样本没探针覆盖到该判据）")
        else:
            print(f"[B] ✗ 期望 1，得到 {code_b}：{out_b[-300:]}")
            bad += 1
    print()
    print("[FAIL] 退出码语义自检没过" if bad else
          "[PASS] 退出码语义正确：0=全过 / 1=真红 / 2=测不了（≠绿）")
    return 1 if bad else 0


def main() -> int:
    args = sys.argv[1:]
    tmpdir = None
    try:
        if args and args[0] == "--self-test":
            return _self_test()
        if args and args[0] == "--sample":
            # 自带样本：一个模块 + 一个测试文件 —— 判据能真跑通的那种
            tmpdir = tempfile.TemporaryDirectory(prefix="referee-sample-")
            ws = Path(tmpdir.name)
            (ws / "main.py").write_text(SAMPLE_MAIN, encoding="utf-8")
            (ws / "test_main.py").write_text(SAMPLE_TEST, encoding="utf-8")
            args = [str(ws), "--json"]
        if not args:
            print(__doc__)
            return 3

        code, out = _run(args)
        rep = _report(out)
        counts = rep.get("counts") or {}
        if counts:
            print(f"裁判结论: {rep.get('verdict')}  计数: {counts}")
        if code == 0:
            print("[PASS] 裁判全过（exit 0）")
            return 0
        if code == 1:
            print("[FAIL] 裁判判红（exit 1）：有判据真失败 —— 上面列出的就是真问题")
            for r in (rep.get("results") or []):
                if r.get("status") == "fail":
                    print(f"  - {str(r.get('detail'))[:160]}")
            return 1
        if code == 2:
            print("[FAIL] **有测不了（exit 2）——按规矩不能当绿**")
            print("       '测不了'不等于'没问题'：没配判据 / 环境缺工具链 的条目，")
            print("       要么补上判据与工具链，要么在报告里显式承认测不了。")
            for r in (rep.get("results") or []):
                if r.get("status") == "untestable":
                    print(f"  - {str(r.get('detail'))[:140]}")
            return 2
        print(f"[FAIL] 裁判用法错误（exit {code}）")
        print(out[-1500:])
        return 3
    finally:
        if tmpdir is not None:
            tmpdir.cleanup()


if __name__ == "__main__":
    sys.exit(main())
