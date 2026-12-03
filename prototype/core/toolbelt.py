"""工具注册表：把引擎内部能力变成远端**看得见、调得动**的菜单。

为什么要有这一层（2026-12-03 用户口径："他没有比较自己写脚本和已有工具的成本"）：
    远端唯一的 IO 通道原本只有 `@RUN` 跑命令 —— 看仓库结构、搜代码、跑验收，
    它全都得自己现写 python 脚本。不是它不会选，是**菜单没给它**：
    引擎内部明明有探针、裁判、230 个 check 脚本、备份撤销，但它一个都看不见。
    这里把这些能力注册成带"适用场景 + 成本"的条目，经 `@TOOL` 协议暴露：
    工具匹配就用工具，自写脚本是最后手段 —— 这是给远端的 IO 设备抽象。

纪律：
    - 工具只**读**或跑判据，不改文件（改文件仍走主作者的整份文件通道）；
    - 每次 `run_tool` 绝不抛异常，失败也是可观测结果（与 probe 同纪律）；
    - 敏感路径与仓库越界同样拦截（复用 sandbox 的规则）。
"""
from __future__ import annotations

import json
import os
import re
import shlex
import time
from pathlib import Path

from . import sandbox as _sb

# walk 时跳过的目录（与 referee 临时副本的 ignore 口径一致）
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv",
              ".sixcoder", "dist", "build", ".pytest_cache", ".mypy_cache"}
_MAX_FILES = 200          # inspect_tree 最多列的文件数
_MAX_HITS = 60            # search_code 最多返回的命中数
_MAX_READ_CHARS = 12000   # read_file 单文件上限（超了尾部截断并声明）


def parse_args(args: str) -> dict[str, str]:
    """`pattern=def cli_run paths=a.py,b.py` → dict。裸词归到 arg0/arg1…；
    值里带空格时裸词并回前一个 key（远端写 `pattern=def cli_run` 通常不加引号）。"""
    out: dict[str, str] = {}
    bare: list[str] = []
    try:
        parts = shlex.split(args or "")
    except ValueError:
        parts = (args or "").split()
    last_key = None
    for p in parts:
        if "=" in p:
            k, _, v = p.partition("=")
            out[k.strip()] = v.strip()
            last_key = k.strip()
        elif last_key:
            out[last_key] = (out[last_key] + " " + p).strip()
        else:
            bare.append(p)
    for i, b in enumerate(bare):
        out[f"arg{i}"] = b
    return out


# ---------------------------------------------------------------- 各工具实现

def _iter_files(ws: Path):
    for root, dirs, files in os.walk(ws):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".")]
        for f in files:
            yield Path(root) / f


def _rel(ws: Path, p: Path) -> str:
    return p.relative_to(ws).as_posix()


def tool_inspect_tree(ws: Path, a: dict) -> dict:
    """仓库结构 + 每文件行数。远端"先看清地形"的第一步，比它自己写 walk 脚本省 2 步预算。"""
    rows: list[str] = []
    for p in sorted(_iter_files(ws), key=lambda x: _rel(ws, x)):
        if len(rows) >= _MAX_FILES:
            rows.append(f"…（超过 {_MAX_FILES} 个文件已截断）")
            break
        try:
            n = sum(1 for _ in p.open(encoding="utf-8", errors="replace"))
        except OSError:
            n = -1
        rows.append(f"{_rel(ws, p)}  ({n} 行)")
    return {"ok": True, "detail": "\n".join(rows), "files": len(rows)}


def tool_search_code(ws: Path, a: dict) -> dict:
    """工作区内正则搜索，返回 文件:行:内容。远端找定义/调用点用这个，别再自写扫描脚本。"""
    pat = a.get("pattern") or a.get("arg0") or ""
    if not pat:
        return {"ok": False, "detail": "缺 pattern，例：@TOOL search_code pattern=def cli_run"}
    try:
        rx = re.compile(pat)
    except re.error:
        rx = re.compile(re.escape(pat))          # 正则写歪了就按字面找，不报错不浪费一步
    hits: list[str] = []
    for p in _iter_files(ws):
        if p.suffix not in (".py", ".js", ".ts", ".vue", ".html", ".json",
                            ".toml", ".yaml", ".yml", ".md", ".txt", ".css"):
            continue
        try:
            for i, line in enumerate(p.open(encoding="utf-8", errors="replace"), 1):
                if rx.search(line):
                    hits.append(f"{_rel(ws, p)}:{i}: {line.strip()[:200]}")
                    if len(hits) >= _MAX_HITS:
                        return {"ok": True, "detail": "\n".join(hits)
                                + f"\n…（已达 {_MAX_HITS} 条上限）", "hits": len(hits)}
        except OSError:
            continue
    if not hits:
        return {"ok": True, "detail": "（无命中）", "hits": 0}
    return {"ok": True, "detail": "\n".join(hits), "hits": len(hits)}


def tool_read_file(ws: Path, a: dict) -> dict:
    """读单个文件（仓库内相对路径；敏感路径拦截）。"""
    rel = a.get("path") or a.get("arg0") or ""
    if not rel:
        return {"ok": False, "detail": "缺 path，例：@TOOL read_file path=cli_core.py"}
    p = (ws / rel.replace("\\", "/")).resolve()
    try:
        p.relative_to(ws)
    except ValueError:
        return {"ok": False, "detail": f"路径越界：{rel}"}
    for pat in _sb.SENSITIVE_PATH:
        if pat.search(str(p)):
            return {"ok": False, "detail": f"敏感路径，不给读：{rel}"}
    if not p.is_file():
        return {"ok": False, "detail": f"文件不存在：{rel}"}
    try:
        body = p.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"ok": False, "detail": f"读不了：{exc}"}
    if len(body) > _MAX_READ_CHARS:
        body = body[:_MAX_READ_CHARS] + f"\n…（超过 {_MAX_READ_CHARS} 字符已截断）"
    return {"ok": True, "detail": body}


def tool_run_probe(ws: Path, a: dict) -> dict:
    """跑一条探针定义（kind/entry/args/stdout_has…），看某条能力现在到底在不在。"""
    from . import probe as _probe
    if not a:
        return {"ok": False,
                "detail": "缺探针字段，例：@TOOL run_probe kind=cli entry=main.py args=count stdout_has=2"}
    probe = dict(a)
    if "args" in probe:
        try:
            probe["args"] = shlex.split(str(probe["args"]))
        except ValueError:
            probe["args"] = str(probe["args"]).split()
    r = _probe.run(ws, probe, out_cap=1200)
    detail = json.dumps({k: r.get(k) for k in ("ok", "detail", "exit")},
                        ensure_ascii=False)
    ev = r.get("evidence") or {}
    if ev:
        detail += "\nstdout尾部：" + str(ev.get("stdout") or "")[:800]
        if ev.get("stderr"):
            detail += "\nstderr尾部：" + str(ev.get("stderr"))[:400]
    return {"ok": bool(r.get("ok")), "detail": detail}


def tool_referee(ws: Path, a: dict) -> dict:
    """跑外部裁判全套判据（在临时副本上，原项目零写入）。"""
    try:
        import referee as _ref                       # prototype 根下的顶层模块
    except ImportError as exc:
        return {"ok": False, "detail": f"裁判模块加载失败：{exc}"}
    stack = a.get("stack") or None
    paths = [s.strip() for s in (a.get("paths") or "").split(",") if s.strip()] or None
    try:
        rep = _ref.referee(ws, stack=stack, paths=paths)
    except Exception as exc:                         # noqa: BLE001
        return {"ok": False, "detail": f"裁判跑不动：{type(exc).__name__}: {exc}"}
    lines = [f"verdict={rep['verdict']} counts={rep['counts']} "
             f"stack={rep.get('stack')} files={rep.get('files_checked')}"]
    for f in (rep.get("locate") or {}).get("findings", [])[:6]:
        where = f["file"] + (f":{f['line']}" if f.get("line") else "")
        lines.append(f"- [{f['status']}] {f['judge']} @ {where or '（无位置）'}")
    return {"ok": rep["verdict"] == "pass",
            "detail": "\n".join(lines),
            "verdict": rep["verdict"], "counts": rep["counts"]}


def tool_checks(ws: Path, a: dict) -> dict:
    """按关键词列出 check 脚本（名称或 docstring 首行命中）——让远端知道验收口径有哪些。"""
    kw = (a.get("keyword") or a.get("arg0") or "").lower()
    checks_dir = ws / "checks"
    if not checks_dir.is_dir():                      # 裁判的临时副本不带 checks
        return {"ok": True, "detail": "（本副本没有 checks/ 目录；判据由外部裁判代跑）"}
    rows: list[str] = []
    for p in sorted(checks_dir.glob("check_*.py")):
        first = ""
        try:
            for ln in p.open(encoding="utf-8", errors="replace"):
                s = ln.strip()
                if s and not s.startswith("#") and s != '"""':
                    first = s.strip('"')
                    break
        except OSError:
            pass
        if kw and kw not in p.name.lower() and kw not in first.lower():
            continue
        rows.append(f"{p.name}  {first[:80]}")
    return {"ok": True,
            "detail": ("\n".join(rows) or "（无匹配）") + f"\n共 {len(rows)} 个",
            "matched": len(rows)}


def tool_journal(ws: Path, a: dict) -> dict:
    """查备份/撤销历史（最近 20 条）。远端改坏之前先看看有什么可退回。"""
    jf = ws / ".sixcoder" / "journal.jsonl"
    if not jf.is_file():
        return {"ok": True, "detail": "（还没有备份历史）"}
    rows = [ln for ln in jf.read_text(encoding="utf-8").splitlines() if ln.strip()]
    out = rows[-20:]
    pretty = []
    for ln in out:
        try:
            e = json.loads(ln)
            pretty.append(f"{e.get('ts')}  {e.get('action')}  {e.get('rel')}  备份={e.get('backup')}")
        except Exception:                            # noqa: BLE001
            continue
    return {"ok": True, "detail": "\n".join(pretty) or "（空）",
            "total": len(rows), "kept": len(pretty)}


# ---------------------------------------------------------------- 注册表

# (id, 描述, 适用场景, 成本口径, 实现)
TOOLBOX: dict[str, dict] = {
    "inspect_tree": dict(
        desc="列仓库结构 + 每文件行数",
        scene="动手改代码之前先看清地形",
        cost="1 次调用 ≈ 你自写 walk 脚本再跑一遍的成本，但零风险且带行数",
        fn=tool_inspect_tree),
    "search_code": dict(
        desc="工作区内正则搜索（文件:行:内容）",
        scene="找定义/调用点/用法示例",
        cost="远低于自写脚本：不用花一步命令预算，结果直接进证据",
        fn=tool_search_code),
    "read_file": dict(
        desc="读单个文件（上限 12k 字符）",
        scene="细看某个文件全文",
        cost="比 @RUN type 便宜：不经 shell，敏感路径有拦截",
        fn=tool_read_file),
    "run_probe": dict(
        desc="跑一条探针定义，看某条能力在不在",
        scene="验证一个具体行为（cli/pytest/http/sql…）",
        cost="与探针同口径：真执行、真退出码，绝不抛异常",
        fn=tool_run_probe),
    "referee": dict(
        desc="跑外部裁判全套判据，拿三档判定（pass/fail/untestable）",
        scene="想知道自己改完之后验收过不过 —— 别猜，问裁判",
        cost="判据全跑一遍（秒级），在临时副本上不影响原目录",
        fn=tool_referee),
    "checks": dict(
        desc="按关键词列出 check 自检脚本",
        scene="想知道引擎会从哪些角度验收你",
        cost="纯列表，几乎零成本",
        fn=tool_checks),
    "journal": dict(
        desc="查备份/撤销历史（最近 20 条）",
        scene="想知道改坏之后有什么可退回",
        cost="纯读取",
        fn=tool_journal),
}

# 注意 [ \t] 而不是 \s：\s 会吞掉换行，args 组跨行匹配会吞掉下一个 @TOOL 行
TOOL_RE = re.compile(r"^[ \t]*@TOOL[ \t]+([a-z_]+)(?:[ \t]+(.+?))?[ \t]*$", re.M)


def run_tool(ws, name: str, args: str = "") -> dict:
    """执行一个工具。绝不抛异常 —— 失败也是可观测结果。"""
    ws = Path(ws)
    t = TOOLBOX.get(name)
    if t is None:
        return {"tool": name, "ok": False,
                "detail": f"没有这个工具；可用：{'、'.join(TOOLBOX)}"}
    t0 = time.time()
    try:
        r = t["fn"](ws, parse_args(args))
    except Exception as exc:                         # noqa: BLE001
        r = {"ok": False, "detail": f"工具异常：{type(exc).__name__}: {exc}"}
    r["tool"] = name
    r["took_s"] = round(time.time() - t0, 2)
    return r


def run_tools(text: str, ws, cap: int = 2) -> list[dict]:
    """从作者回复里解析并执行 @TOOL 行（每步至多 cap 个）。"""
    out: list[dict] = []
    for m in list(TOOL_RE.finditer(text or ""))[:cap]:
        out.append(run_tool(ws, m.group(1), m.group(2) or ""))
    return out


def toolbox_prompt() -> str:
    """注入作者提示词的工具菜单（含决策规则）。"""
    lines = ["【你有工具可以用 —— 与其自己写脚本，先用现成的】",
             "调用方式：单独一行写 `@TOOL <名字> [参数]`，结果作为真实证据回给你。"]
    for tid, t in TOOLBOX.items():
        lines.append(f"- @TOOL {tid}：{t['desc']}。适用：{t['scene']}。成本：{t['cost']}")
    lines.append("决策规则：任务与工具适用场景匹配时**先用工具**；"
                 "自写脚本只在没有匹配工具时才是最后手段。")
    return "\n".join(lines)
