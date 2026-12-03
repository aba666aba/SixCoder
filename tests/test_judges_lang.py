"""多语言判据包测试（按技术栈切换验证命令）。

## 证明什么

1. 每种语言都能选到自己的验证命令（不是只支持 Python）
2. 好代码判绿、坏代码判红，且原因具体
3. 工具链没装时明确判"没法验证"，**不是判通过**
4. 不认识的语言明说 UNSUPPORTED，不编一个默认方式
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "prototype"))

from core import judges as J          # noqa: E402
from core import judges_lang as JL    # noqa: E402


def _proj(files: dict) -> Path:
    ws = Path(tempfile.mkdtemp(prefix="langjudge-"))
    for rel, text in files.items():
        p = ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return ws


def _ctx(ws: Path, lang: str) -> J.JudgeContext:
    return J.JudgeContext(ws=ws, extras={"lang": lang, "timeout": 120})


def test_good_python_passes():
    ws = _proj({"m.py": "def f():\n    return 1\n"})
    r = JL.judge_typecheck(_ctx(ws, "python"))
    assert r.ok is True, r.detail
    assert r.evidence_kind == "exit_code"


def test_bad_python_fails():
    ws = _proj({"m.py": "def f(\n    return 1\n"})
    r = JL.judge_typecheck(_ctx(ws, "python"))
    assert r.ok is False
    assert "SyntaxError" in r.detail or "Error" in r.detail


def test_good_javascript_passes():
    ws = _proj({"index.js": "const x = 1;\nconsole.log(x);\n"})
    r = JL.judge_typecheck(_ctx(ws, "javascript"))
    assert r.ok is True, r.detail
    assert "node" in r.detail


def test_bad_javascript_fails():
    ws = _proj({"index.js": "const x = ;\n"})
    r = JL.judge_typecheck(_ctx(ws, "javascript"))
    assert r.ok is False
    assert "SyntaxError" in r.detail


def test_good_c_passes():
    ws = _proj({"main.c": '#include <stdio.h>\nint main(void) { return 0; }\n'})
    r = JL.judge_typecheck(_ctx(ws, "c"))
    assert r.ok is True, r.detail
    assert "gcc" in r.detail


def test_bad_c_fails():
    ws = _proj({"main.c": '#include <stdio.h>\nint main(void) { printf("x") return 0; }\n'})
    r = JL.judge_typecheck(_ctx(ws, "c"))
    assert r.ok is False
    assert "error" in r.detail.lower()


def test_unknown_language_is_unsupported_not_pass():
    """不认识的语言必须判红并说 UNSUPPORTED，不能编个默认方式糊弄。"""
    ws = _proj({"x.zzz": "whatever\n"})
    r = JL.judge_typecheck(_ctx(ws, "brainfuck"))
    assert r.ok is False
    assert "不认识的语言" in r.detail


def test_missing_toolchain_is_not_pass(monkeypatch):
    """工具链没装 = 没法验证，不是通过。这是 props.py:414 之后的口径。

    2026-12-03：原来靠"本机恰好没装 rustc"来触发（CI 的 ubuntu 镜像自带 ruby、
    Windows runner 还装了 JDK → 前提不成立，用例红）。现在**自己控制**这个前提。
    """
    ws = _proj({"x.rs": "fn main() {}\n"})
    monkeypatch.setattr(JL, "_has_toolchain", lambda cfg: (False, "测试：假装没装"))
    r = JL.judge_typecheck(_ctx(ws, "rust"))
    assert r.ok is False, "工具链缺失不该判通过"
    assert r.evidence_kind == "toolchain" or "缺工具链" in r.detail


def test_no_typecheck_cmd_is_explicit_skip(monkeypatch):
    """没有类型检查命令时，状态要说清是跳过，不伪装成验证通过。"""
    from core import lang as _lang
    ws = _proj({"x.rb": "puts 1\n"})
    # ① 工具链缺失优先：判"没法验证"，不判通过
    monkeypatch.setattr(JL, "_has_toolchain", lambda cfg: (False, "测试：假装没装"))
    r = JL.judge_typecheck(_ctx(ws, "ruby"))
    assert r.ok is False
    assert r.evidence_kind == "toolchain"
    # ② 工具链在、但这个语言没配类型检查命令 → **显式跳过**（ok=True 但类型是 no-typecheck）
    monkeypatch.setattr(JL, "_has_toolchain", lambda cfg: (True, ""))
    cfg = dict(_lang.LANGS.get("ruby") or {})
    cfg["typecheck_cmd"] = []
    monkeypatch.setitem(_lang.LANGS, "ruby", cfg)
    r2 = JL.judge_typecheck(_ctx(ws, "ruby"))
    assert r2.ok is True
    # GateResult(gate, ok, evidence_kind, evidence_ref, detail, ms)：
    # 「显式跳过」是 evidence_kind=config + evidence_ref=no-typecheck
    assert r2.evidence_kind == "config" and r2.evidence_ref == "no-typecheck"


def test_all_judges_applicable_to_every_stack():
    """lang.* 判据用 ANY_STACK：语言由项目决定，不由外层栈决定。"""
    reg = J.build_default_registry()
    JL.register_lang(reg)
    for stack in ("fastapi", "cli", "python", "django", "unknown_stack"):
        keys = {j.key for j in reg.for_stack(stack)}
        assert "lang.typecheck" in keys, f"{stack} 栈缺少 lang.typecheck"
        assert "lang.tests" in keys, f"{stack} 栈缺少 lang.tests"
