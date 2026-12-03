"""外部裁判位（2026-12-03）—— 判定权外置，修复能力不丢。

## 定位

SixCoder 转型为「裁判」：**任何 coding agent（Claude / DSH / Cursor / 人）写出的代码，
都能拿这里跑一遍，得到一份"能证明什么 / 不能证明什么"的诚实报告。**

这是当前 self-graded agent 缺的那一层 external ground truth：
Claude 说"测试通过了"是它自己说的；这里的每条判据都真跑（编译 / import / HTTP / pytest / 探针）。

## 两档形态（2026-12-03 用户纠正后补全）

1. **判**：默认模式，一次性判定 + `--locate` 定位清单（当别人的眼睛）。
2. **判 + 自修**：`--repair` 模式，复用 `selfcheck_loop` 的循环骨架——
   远端照旧自己跑命令、看真实输出、自己改文件（DSH 那套能力**保留**），
   但每一步"过没过"由 judge 实测（判定权**外置**，不信远端自报 @DONE）。
   这就是"裁判 + 自修复闭环"：不是砍掉远端的手，是给它装上可信的眼睛。

## 铁律（和「报告不说谎」一致）

1. **只读**：不写任何文件、不碰产物仓、不改 git。唯一例外是判据自己为了真跑而建的临时目录
   （由 `probe.py` 管理，跑完即清；裁判本体不写业务路径）。
2. **三档口径**：`pass`（真跑过）/ `fail`（真失败）/ `untestable`（没配置 / 没判据 / 跑不起来）。
   **untestable 绝不判通过** —— 这是 `props.py` 未知 kind 静默通过那个坑的推广。
3. **诚实退出码**：0=全过、1=有失败、2=有测不了（CI 里 2 不等于绿）。
4. **不猜栈**：`project_stack` 认不出就用 `--stack` 显式指定，不默默回退 fastapi 跑一堆 HTTP 判据。

## 用法

    python referee.py <项目目录>                    # 人读表格
    python referee.py <项目目录> --json             # 机读（给 CI / agent）
    python referee.py <项目目录> --stack cli        # 显式指定栈
    python referee.py <项目目录> --paths a.py,b.py  # 只验指定文件
    python referee.py <项目目录> --repair           # 判+自修闭环（远端自跑自改，judge 判定）
    python referee.py <目录> --repair --max-steps 6 --dry-run  # 只出方案不改原目录

退出码：0 全过 / 1 有失败 / 2 有测不了 / 3 用法错误（路径不存在等）。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# 与 cli.py 一致的编码处理：Windows 控制台中文不乱码
try:
    from core.console import encode_stdout
    encode_stdout()
except Exception:                                          # noqa: BLE001
    pass

from core import judges as J                                # noqa: E402
from core.gates import GateResult                           # noqa: E402

PASS = "pass"
FAIL = "fail"
UNTESTABLE = "untestable"

# 判据 detail 里出现这些关键词 → 判"测不了"而不是"失败"。
# 这是「报告不说谎」的核心：没配置 ≠ 没通过。
_UNTESTABLE_MARKERS = (
    "没有 ", "没配置", "未配置", "not configured", "no-probes",
    "no-probe-of-kind", "没有可验收", "无法验证", "no test", "没有测试",
    # 环境/工具链缺失 = 测不了，不是代码写错了
    "no module named", "not found", "command not found", "不是内部或外部命令",
    "无法找到", "没有安装", "工具链", "未安装", "No module",
)

# 复制到隔离副本时跳过的目录/文件（运行期产物、第三方大目录、构建输出）。
_COPY_SKIP = (
    ".git", "node_modules", "__pycache__", ".venv", "venv", "*.pyc", "*.pyo",
    "*.log", ".pytest_cache", ".mypy_cache", "dist", "dist-installer", "build",
    "release", "target", "_sandbox", ".sixcoder", "*.egg-info",
)
_MAX_COPY_PATH = 180      # Windows 传统 MAX_PATH(260) 的安全余量


def _copy_ignore(src: str, names: list[str]) -> set[str]:
    """复制到隔离副本时的排除：**清单 + Windows 长路径保护**。

    为什么要有长路径保护（实测 2026-12-03，裁判跑 SixCoder 自己时暴露）：
    仓库里的 `dist-installer/`（解包后的安装产物）路径深到 300+ 字符，
    copytree 直接报 WinError 206「文件名或扩展名太长」——**裁判连启动都失败**。
    深路径在别的仓库同样常见（node_modules、构建产物、多层 target/），
    所以除了清单再按长度兜一道：超长的直接不复制（判据只关心源码，缺了只会
    如实记成"测不了"，不会伪装成通过）。
    """
    pat = shutil.ignore_patterns(*_COPY_SKIP)
    drop = set(pat(src, names))
    for n in names:
        if n in drop:
            continue
        try:
            if len(str(Path(src) / n)) > _MAX_COPY_PATH:
                drop.add(n)
        except OSError:
            drop.add(n)
    return drop



def _classify(r: GateResult) -> str:
    """把 GateResult 归到三档之一。"""
    if r.ok:
        return PASS
    detail = (r.detail or "")
    # 配置类证据明确是"没东西可验"，不是"验了没过"
    if r.evidence_kind in ("config", "skip", "missing") or any(m in detail for m in _UNTESTABLE_MARKERS):
        return UNTESTABLE
    return FAIL


def _files(ws: Path, only: list[str] | None) -> tuple[str, ...]:
    """收集要验的相对路径。默认全仓 *.py（判据大多针对 Python），显式 --paths 优先。"""
    if only:
        return tuple(p.replace("\\", "/") for p in only)
    out: list[str] = []
    for p in sorted(ws.rglob("*.py")):
        rel = p.relative_to(ws).as_posix()
        # 排除运行期/第三方/缓存，和夜班口径一致
        if any(seg in rel for seg in (".git", "node_modules", "__pycache__", ".sixcoder", ".venv", "venv/")):
            continue
        out.append(rel)
    return tuple(out)


def referee(ws: Path, stack: str | None = None, paths: list[str] | None = None,
            timeout: int = 180, test_timeout: int = 300,
            in_place: bool = False) -> dict[str, Any]:
    """对 ws 跑一轮外部验收，返回结构化报告。

    默认在**临时副本**上跑：判据真跑子进程时会经 sandbox 写 `.sixcoder/audit.jsonl`、
    产生 `__pycache__` 等副产物，隔离副本保证原项目绝对只读（CI 语义）。
    """
    source = ws.resolve()
    t0 = time.time()

    if not source.is_dir():
        raise ValueError("项目目录不存在：" + str(source))

    tmpdir: tempfile.TemporaryDirectory[str] | None = None
    if in_place:
        ws = source
    else:
        tmpdir = tempfile.TemporaryDirectory(prefix="sixcoder-referee-")
        ws = Path(tmpdir.name) / "workspace"
        shutil.copytree(source, ws, ignore=_copy_ignore)
    try:
        return _referee_inner(ws, source, stack, paths, timeout, test_timeout, in_place, t0)
    finally:
        if tmpdir is not None:
            tmpdir.cleanup()   # 判据产生的所有副产物随临时区一起消失


def _referee_inner(ws: Path, source: Path, stack: str | None, paths: list[str] | None,
                   timeout: int, test_timeout: int, in_place: bool,
                   t0: float) -> dict[str, Any]:
    actual_stack, judges = J.judges_for_project(ws)
    if stack:
        actual_stack = stack.strip().lower()
        judges = J.full_registry().for_stack(actual_stack)

    rels = _files(ws, paths)
    ctx = J.JudgeContext(
        ws=ws,
        paths=rels,
        changed={},
        contract="",
        node_kind="impl",
        extras={"timeout": timeout, "test_timeout": test_timeout},
    )

    # 「没东西可验」必须明说，不能让 0 个文件被判据判成"全部通过"。
    # SixCoder 的静态判据在空路径集上会返回 ok=True（"0 个文件没有重名"之类），
    # 这是"报告不说谎"的漏洞 —— 裁判位必须在这里拦住，
    # 否则一个空目录/纯 HTML 项目会拿到 13 个 PASS 的假绿报告。
    no_target = not rels
    results: list[dict[str, Any]] = []
    for j in judges:
        tj = time.time()
        if no_target and not j.key.startswith("probe."):
            results.append({
                "key": j.key,
                "applies_to": sorted(j.applies_to),
                "status": UNTESTABLE,
                "ok": False,
                "evidence_kind": "no-target",
                "evidence_ref": "",
                "detail": "项目里没有可验的 Python 文件（静态判据在空集上判过不算数）",
                "elapsed_ms": 0,
            })
            continue
        try:
            r: GateResult = j.check(ctx)
        except Exception as exc:                            # noqa: BLE001
            # 判据自己崩了 = 测不了（不是判过，也不是把 agent 判死）
            r = GateResult(j.key, False, "engine_error", "judge-crashed",
                           f"判据执行异常 {type(exc).__name__}: {exc}")
        results.append({
            "key": j.key,
            "applies_to": sorted(j.applies_to),
            "status": _classify(r),
            "ok": bool(r.ok),
            "evidence_kind": r.evidence_kind,
            "evidence_ref": r.evidence_ref,
            "detail": r.detail,
            "elapsed_ms": r.elapsed_ms or int((time.time() - tj) * 1000),
        })

    counts = {PASS: 0, FAIL: 0, UNTESTABLE: 0}
    for row in results:
        counts[row["status"]] += 1

    # 总评口径：有任何 fail → exit 1；无 fail 但有 untestable → exit 2；否则 0
    if counts[FAIL]:
        verdict, exit_code = "fail", 1
    elif counts[UNTESTABLE]:
        verdict, exit_code = "partial", 2
    else:
        verdict, exit_code = "pass", 0

    return {
        "tool": "sixcoder-referee",
        "version": "1.0.0",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "workspace": str(source),
        "isolated": not in_place,
        "stack": actual_stack,
        "stack_source": "explicit" if stack else "detected",
        "files_checked": len(rels),
        "judges_total": len(judges),
        "counts": counts,
        "verdict": verdict,
        "exit_code": exit_code,
        "results": results,
        "elapsed_ms": int((time.time() - t0) * 1000),
        # 明确写清能证明什么、不能证明什么 —— 报告不说谎的落点
        "can_prove": [r["key"] for r in results if r["status"] == PASS],
        "cannot_prove": [r["key"] for r in results if r["status"] == UNTESTABLE],
        "failed": [r["key"] for r in results if r["status"] == FAIL],
        "locate": _locate(results),
    }


# ── 判 + 自修闭环（2026-12-03 用户纠正后补全）────────────────

REPAIR_PROMPT = """你是这个仓库的实现者，正在修一批被外部裁判判红的问题。

@PROFILE@

【当前裁判判红/测不了的判据（唯一的事实来源，都是真跑出来的）】
@EVIDENCE@

【当前代码（你要在此基础上修，不要另起一套）】
@CODE@

【你有两个通道】
1. 看：单独一行写 `@RUN <命令>`，引擎执行后把**真实 stdout/stderr/退出码**回给你。
   能跑组合命令（管道 |、串联 &&/;、重定向 >）、装依赖（pip install）、
   看 git 状态（git status/diff/log）、联网诊断（curl）；
   每条消息最多 @CMDS@ 条命令、2 个工具调用。先跑再改，不要凭想象。
@TOOLS@
   也可以派子智能体并行研究：单独一行 `@SPAWN id=a <只读研究任务>`（每步最多 3 个），
   结论先过审核员再回给你 —— 但改文件仍然只有你。
2. 改：交回**整份文件**（不要 diff、不要省略号）：
   === FILE: 相对路径.py
   （整份文件的全部内容）
   === END
   只许改这些路径：@MODS@（其它路径写入会被拒绝）。

【收工】
你判断全部通过后，输出单独一行 `@DONE`。
**铁律**：判定权在外部裁判，不在你。你说 @DONE 不算数，裁判会重跑所有判据；
第 @MAX@ 步还没过就停手，如实报告卡在哪。不要改验收命令、不要写死输出骗判据。
"""


def repair_loop(source: Path, *, max_steps: int = 6, llm=None,
                stack: str | None = None, paths: list[str] | None = None,
                dry_run: bool = True) -> dict[str, Any]:
    """判 + 自修闭环：远端自跑自改，判定权始终在 judge。

    在**临时副本**上改（原项目只读）：每步先跑 referee 拿真实判定，
    把失败判据的定位清单喂给远端；远端可 @RUN 看输出、交回整份文件改；
    改完重判，直到全过或步数到顶。

    dry_run=True（默认）：只返回改后的文件与 diff，**不写回原目录**。
    dry_run=False：把通过判定的最终文件写回原目录（显式 opt-in）。
    """
    from core import selfcheck_loop as SL

    source = source.resolve()
    if not source.is_dir():
        raise ValueError("项目目录不存在：" + str(source))
    if llm is None:
        from core import blueprint as _bp
        llm = _bp._default_llm

    tmp = tempfile.TemporaryDirectory(prefix="sixcoder-repair-")
    ws = Path(tmp.name) / "workspace"
    shutil.copytree(source, ws, ignore=_copy_ignore)
    # 可改文件 = 显式 paths，或全仓 .py
    rels = list(_files(ws, paths))
    allowed = rels[:SL.MAX_MODULES]
    # 远端自己写测试是 DSH 的核心能力，必须保留：
    # 允许在已有文件的同级新建 test_*.py（否则它修好代码却补不了测试，会被 assertions 永远判红）。
    for rel in list(allowed):
        t = Path(rel).with_name("test_" + Path(rel).name)
        ts = t.as_posix()
        if ts not in allowed and len(allowed) < SL.MAX_MODULES:
            allowed.append(ts)
    if not allowed:
        return {"ok": False, "stop": "没有可修改的 Python 文件", "steps": 0,
                "changed": [], "report": None, "files": {}}

    def verdict() -> dict[str, Any]:
        # 每次重判都重新扫文件 —— 远端新建的 test_*.py 必须能被下一轮判据看到，
        # 否则它补了测试却被判"没有测试文件"，陷入假红。
        return referee(ws, stack=stack, paths=None if not paths else rels)

    history: list[dict[str, Any]] = []
    changed: list[str] = []
    convo: list[dict[str, str]] = []
    stop = "步数到顶"
    report = verdict()

    try:
        for step in range(1, max(1, max_steps) + 1):
            report = verdict()
            # 闭环成功条件 = 零真失败（untestable 是环境/配置缺失，不是代码没修好）
            if report["counts"][FAIL] == 0:
                stop = "全部可验判据通过" if report["counts"][UNTESTABLE] == 0 else "可验判据全过（部分测不了，见报告）"
                break
            loc = report["locate"]["findings"]
            if not loc:
                stop = "没有可诊断的失败证据（判据未给出定位）"
                break

            # 证据块：真实判据原文 + 精确位置，不给修复答案
            evlines = ["【外部裁判实测结果 —— 唯一事实来源】"]
            for f in loc:
                where = (f["file"] + (":" + str(f["line"]) if f["line"] else "")) if f["file"] else "（判据未给出位置）"
                evlines.append(f"- [{f['status']}] {f['judge']} @ {where}")
                evlines.append("  " + f["evidence"].replace("\n", " | ")[:300])
            ev = "\n".join(evlines)

            def read_code() -> str:
                parts = []
                for m in allowed:
                    try:
                        body = (ws / m).read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        continue
                    if len(body) > SL.MAX_MODULE_CHARS:
                        body = body[:SL.MAX_MODULE_CHARS] + "\n…（过长截断）"
                    parts.append(f"--- {m} ---\n{body}")
                return "\n".join(parts)

            prompt = (REPAIR_PROMPT.replace("@EVIDENCE@", ev)
                      .replace("@CODE@", read_code())
                      .replace("@PROFILE@", SL._ability.profile_prompt(ws)
                               or "（还没有你的历史画像：头几次任务按普通任务对待）")
                      .replace("@TOOLS@", "\n" + SL._tools.toolbox_prompt())
                      .replace("@MODS@", "、".join(allowed))
                      .replace("@MAX@", str(max_steps))
                      .replace("@CMDS@", str(SL.CMDS_PER_STEP)))
            if not convo:
                convo = [{"role": "user", "content": prompt}]
            else:
                convo.append({"role": "user", "content": prompt})

            r = SL._call(llm, prompt, messages=convo)
            if not r.get("ok"):
                stop = f"远端调用失败：{r.get('error')}"
                break
            text = str(r.get("answer") or "")
            convo.append({"role": "assistant", "content": text})

            ran = []
            for cmd in SL.RUN_RE.findall(text)[:SL.CMDS_PER_STEP]:
                e = SL.run_cmd(ws, cmd)
                ran.append(e)
            # 工具通道：作者点名用引擎内的现成能力（裁判/探针/搜代码…）
            tool_r = SL._tools.run_tools(text, ws, cap=2)
            # 子智能体通道：并发研究 + 审核员把关（结论只进证据，不改文件）
            subs = [(m.group(1), m.group(2))
                    for m in list(SL.SPAWN_RE.finditer(text))[:SL.SPAWN_MAX_PER_STEP]]
            spawn_r = []
            if subs:
                spawn_r = SL._run_spawns(ws, subs, llm, ev)
                spawn_ev = SL.spawn_evidence(spawn_r)
                ran += [{"cmd": e["cmd"], "exit": e["exit"], "out": e["out"], "err": ""}
                        for e in spawn_ev]
            writes, rejected = SL.parse_files(text, allowed)
            wrote = SL.apply_files(ws, writes)
            if wrote:
                changed.extend(w for w in wrote if w not in changed)
            history.append({"step": step, "verdict": report["verdict"],
                            "ran": [{"cmd": e.get("cmd"), "exit": e.get("exit")} for e in ran],
                            "tools": [{"tool": e.get("tool"), "ok": e.get("ok")} for e in tool_r],
                            "spawns": [{"id": r.get("id"), "verdict": (r.get("review") or {}).get("verdict")}
                                       for r in spawn_r],
                            "wrote": wrote, "rejected": rejected})
            if re.search(r"^\s*@DONE\s*$", text, re.M):
                stop = "远端自报完成（以裁判为准）"
            if not ran and not wrote and not tool_r and not spawn_r:
                stop = "这一步既没跑命令、没用工具、也没交回文件（空转）"
                break
    finally:
        pass

    report = verdict()
    if report["counts"][FAIL] == 0:
        stop = "全部可验判据通过" if report["counts"][UNTESTABLE] == 0 else "可验判据全过（部分测不了）"
    # 落账：裁判自修的表现进能力账本（与片内自验分开统计）
    SL._ability.log(ws, task_kind="referee_repair",
                    ok=report["counts"][FAIL] == 0, steps=len(history),
                    fixed=len(allowed) - report["counts"][FAIL],
                    still=report["counts"][FAIL], stop=stop, calls=len(history))

    # 收集改后的文件内容（ dry_run 时也返回，供外部决定怎么用）
    files = {}
    for m in sorted(set(changed)):
        p = ws / m
        if p.is_file():
            files[m] = p.read_text(encoding="utf-8", errors="replace")

    # 判断是否写回原目录：只有全过且显式 dry_run=False 才写
    wrote_back = False
    if files and report["counts"][FAIL] == 0 and not dry_run:
        for m, body in files.items():
            (source / m).write_text(body, encoding="utf-8")
        wrote_back = True

    tmp.cleanup()
    return {"ok": report["counts"][FAIL] == 0, "stop": stop,
            "steps": len(history), "changed": sorted(set(changed)),
            "files": files, "wrote_back": wrote_back,
            "report": report, "history": history}


# 从判据原文里提取位置，**只提取不推测**。
_LOC_PATTERNS = (
    re.compile(r"(?P<file>[\w./\\-]+\.(?:py|js|ts|vue|html|json|toml|yaml|yml)):(?P<line>\d+)"),
    re.compile(r"File [\"'](?P<file>[^\"']+)[\"'], line (?P<line>\d+)"),
    re.compile(r"(?P<file>[\w./\\-]+\.(?:py|js|ts|vue|html))[（(]line (?P<line>\d+)"),
)

# 每条判据「该往哪查」的**方向**，不是答案。绝不写怎么改、改成什么。
_HINTS: dict[str, str] = {
    "syntax": "检查该行语法；用 python -m py_compile 复现",
    "import_ok": "检查该模块的导入链；在干净环境 import 复现",
    "lang.typecheck": "检查类型/编译报错的首个位置",
    "lang.tests": "看测试失败的首个用例与断言",
    "tests": "看测试失败的首个用例与断言",
    "assertions": "检查断言是否为空壳/缺失",
    "stub": "找到被判为未实现的函数体",
    "api": "检查路由声明与处理函数是否挂接",
    "security": "检查命中的高危模式上下文",
    "db_rows": "检查 SQL 返回值形态与契约",
    "field_map": "检查字段映射与表列",
}


def _locate(results: list[dict[str, Any]]) -> dict[str, Any]:
    """把判据结果转成给远端的定位清单。

    铁律：只从 evidence/detail 里抽真实位置；抽不到就写 null + "判据未给出位置"，
    **绝不脑补一个看起来合理的文件/行号** —— 那是 self-graded agent 的老毛病。
    """
    findings: list[dict[str, Any]] = []
    for r in results:
        if r["status"] == PASS:
            continue
        detail = r["detail"] or ""
        file = line = None
        for pat in _LOC_PATTERNS:
            m = pat.search(detail)
            if m:
                file = m.group("file").replace("\\", "/")
                line = int(m.group("line"))
                break
        findings.append({
            "judge": r["key"],
            "status": r["status"],
            "file": file,
            "line": line,
            "evidence": detail[:400],          # 原文证据，远端自己核对
            "hint": _HINTS.get(r["key"], "按判据原文定位，不要猜测"),
            "locator_confidence": "exact" if (file and line) else ("file" if file else "none"),
        })

    # 远端可直接复制的紧凑指令块（像编译器报错，不是散文）
    lines = [
        "# 外部裁判定位（证据来自真实判据，不是推测）",
        "# 规则：只改下面列出的位置；locator_confidence=none 的先复现再动手；不要顺手改其它文件。",
    ]
    for f in findings:
        where = (f["file"] + (":" + str(f["line"]) if f["line"] else "")) if f["file"] else "（判据未给出位置）"
        lines.append(f"\n[{f['status'].upper()}] {f['judge']} @ {where}")
        lines.append("  证据: " + f["evidence"].replace("\n", " | ")[:300])
        lines.append("  方向: " + f["hint"])
    if not findings:
        lines.append("\n（没有被判红或测不了的判据）")

    return {
        "findings": findings,
        "brief": "\n".join(lines),
        "rule": "只依据证据定位；无证据处先复现，禁止脑补修复方案。",
    }


def render_text(report: dict[str, Any]) -> str:
    """人读表格。"""
    icon = {PASS: "[PASS]", FAIL: "[FAIL]", UNTESTABLE: "[?]" }
    lines = [
        "SixCoder 外部裁判报告",
        "=" * 56,
        f"项目      : {report['workspace']}",
        f"栈        : {report['stack']} ({report['stack_source']})",
        f"检查文件  : {report['files_checked']}",
        f"判据      : {report['judges_total']} 条 | 过 {report['counts'][PASS]} / 红 {report['counts'][FAIL]} / 测不了 {report['counts'][UNTESTABLE]}",
        f"耗时      : {report['elapsed_ms']} ms",
        "",
    ]
    for r in report["results"]:
        detail = (r["detail"] or "").replace("\n", " ")[:120]
        lines.append(f"  {icon[r['status']]:<8} {r['key']:<22} {detail}")
    lines += [
        "",
        "能证明：" + (", ".join(report["can_prove"]) or "（无）"),
        "测不了：" + (", ".join(report["cannot_prove"]) or "（无）"),
        "没通过：" + (", ".join(report["failed"]) or "（无）"),
        "",
        f"结论：{report['verdict']}  (exit {report['exit_code']})",
        "注：测不了 = 没配置/没判据/判据异常，绝不算通过。",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="referee", description="外部裁判位：只验收代码，不生成不写盘")
    p.add_argument("workspace", help="要验收的项目目录")
    p.add_argument("--stack", default="", help="显式指定栈（认不出时用；不猜）")
    p.add_argument("--paths", default="", help="只验指定文件，逗号分隔（默认全仓 *.py）")
    p.add_argument("--json", action="store_true", help="输出 JSON（给 CI / agent）")
    p.add_argument("--locate", action="store_true", help="只输出给远端的定位清单（证据驱动，不脑补）")
    p.add_argument("--repair", action="store_true", help="判+自修闭环：远端自跑自改，judge 判定（会调远端）")
    p.add_argument("--max-steps", type=int, default=6, help="自修循环最多几步（默认 6）")
    p.add_argument("--apply", action="store_true", help="自修全过后写回原目录（默认 dry-run 只出结果不改）")
    p.add_argument("--in-place", action="store_true", help="在原目录上跑（默认在临时副本上跑以保证原项目只读）")
    p.add_argument("--timeout", type=int, default=180, help="探针超时秒数（默认 180）")
    p.add_argument("--test-timeout", type=int, default=300, help="测试超时秒数（默认 300）")
    args = p.parse_args(argv)

    ws = Path(args.workspace)
    if not ws.is_dir():
        print(f"用法错误：目录不存在 {ws}", file=sys.stderr)
        return 3

    try:
        if args.repair:
            result = repair_loop(
                ws,
                max_steps=args.max_steps,
                stack=args.stack or None,
                paths=[x for x in args.paths.split(",") if x.strip()] or None,
                dry_run=not args.apply,
            )
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(f"自修闭环：{'通过' if result['ok'] else '未通过'} | 步数 {result['steps']} | 停因 {result['stop']}")
                print("改动文件：" + (", ".join(result["changed"]) or "（无）"))
                print("写回原目录：" + ("是" if result["wrote_back"] else "否（dry-run，原目录未动）"))
                if result["report"]:
                    c = result["report"]["counts"]
                    print(f"最终判定：过 {c[PASS]} / 红 {c[FAIL]} / 测不了 {c[UNTESTABLE]}"
                          f"（成功条件=零真红；测不了不算失败）")
            return 0 if result["ok"] else 1
        report = referee(
            ws,
            stack=args.stack or None,
            paths=[x for x in args.paths.split(",") if x.strip()] or None,
            timeout=args.timeout,
            test_timeout=args.test_timeout,
            in_place=args.in_place,
        )
    except Exception as exc:                                # noqa: BLE001
        print(f"裁判执行失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 3

    if args.locate:
        print(report["locate"]["brief"])
    elif args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_text(report))
    return int(report["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
