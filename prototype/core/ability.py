"""模型能力账本：给远端一份**自己的实测画像**——它该知道自己能干什么。

为什么要有这一层（2026-12-03 用户口径："缺少远端模型的能力边界，没有具体数字衡量
模型的能力，以至于远端自己也不知道自己能做到什么，什么是需要外部帮忙的"）：
    引擎一直在积累账：片内自验的步数/修好/卡住原因、裁判自修的成本、空转次数……
    但这些数据只留给引擎复盘，**从没反馈给远端自己**。于是远端每次都默认
    什么都能干 —— 不知道哪些任务它历史上一次通过率 64%，哪些 3 次里 2 次
    步数到顶。就像没有 IO 设备：不知道自己能读什么、什么时候该求外部。
    这里把账汇聚成按任务类型的画像，注入提示词 —— 远端据此自我校准：
    顺手的事直接做，历史表现差的活明说"建议拆解或申请外部协助"。

纪律：
    - 只汇已有真账（selfcheck_loop.repair 收尾落盘），**不脑补、不虚报**；
    - 样本不足时如实声明"样本不足"，绝不拿 1 次成功说成 100% 通过率。
"""
from __future__ import annotations

import json
import time
from collections import defaultdict
from pathlib import Path

LOG_FILE = ".sixcoder/ability_log.jsonl"

# stop 文案 → 结果分类（与 selfcheck_loop.repair 的实际 stop 文案对齐）
_MAXED = ("步数到顶",)
_IDLE = ("空转",)
_REMOTE = ("调用失败",)


def log(ws, *, task_kind: str, ok: bool, steps: int = 0, fixed: int = 0,
        still: int = 0, stop: str = "", cost_cny: float = 0.0,
        calls: int = 0) -> None:
    """追加一条任务账。绝不抛异常 —— 账本坏了不能拖垮主流程。"""
    try:
        d = Path(ws) / ".sixcoder"
        d.mkdir(parents=True, exist_ok=True)
        rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "task_kind": task_kind,
               "ok": bool(ok), "steps": int(steps), "fixed": int(fixed),
               "still": int(still), "stop": str(stop)[:200],
               "cost_cny": round(float(cost_cny or 0.0), 4), "calls": int(calls)}
        with (d / "ability_log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _bucket(rec: dict) -> str:
    """把一条账归到结果桶：过 / 到顶 / 空转 / 远端故障 / 未过。"""
    if rec.get("ok"):
        return "过"
    stop = str(rec.get("stop") or "")
    if any(k in stop for k in _MAXED):
        return "到顶"
    if any(k in stop for k in _IDLE):
        return "空转"
    if any(k in stop for k in _REMOTE):
        return "远端故障"
    return "未过"


def profile(ws) -> dict[str, dict]:
    """按 task_kind 聚合画像。

    返回 {task_kind: {n, pass_rate, avg_steps, maxed_rate, idle_rate,
                      remote_fail_rate, avg_cost}}（样本 0 的类型不出现）。
    """
    f = Path(ws) / LOG_FILE
    if not f.is_file():
        return {}
    rows: list[dict] = []
    try:
        for ln in f.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                try:
                    rows.append(json.loads(ln))
                except Exception:                    # noqa: BLE001
                    continue
    except OSError:
        return {}
    by: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by[str(r.get("task_kind") or "unknown")].append(r)

    out: dict[str, dict] = {}
    for kind, rs in by.items():
        n = len(rs)
        buckets = defaultdict(int)
        steps = 0
        cost = 0.0
        for r in rs:
            buckets[_bucket(r)] += 1
            steps += int(r.get("steps") or 0)
            cost += float(r.get("cost_cny") or 0.0)
        out[kind] = {
            "n": n,
            "pass_rate": buckets["过"] / n,
            "avg_steps": round(steps / n, 1),
            "maxed_rate": buckets["到顶"] / n,
            "idle_rate": buckets["空转"] / n,
            "remote_fail_rate": buckets["远端故障"] / n,
            "avg_cost": round(cost / n, 4),
        }
    return out


_MIN_SAMPLE = 3          # 低于这个样本数不下结论，只声明"样本不足"

_KIND_LABEL = {
    "selfcheck": "片内自验（按判据修代码）",
    "referee_repair": "裁判自修（修外部判红的判据）",
}


def profile_prompt(ws) -> str:
    """生成注入作者提示词的画像块。没有账就返回空串（不注入空段落）。"""
    prof = profile(ws)
    if not prof:
        return ""
    lines = ["【你的实测画像（引擎历史真账聚合，不是恭维也不是批评 —— 用于自我校准）】"]
    for kind, m in prof.items():
        label = _KIND_LABEL.get(kind, kind)
        if m["n"] < _MIN_SAMPLE:
            lines.append(f"- {label}：仅 {m['n']} 次样本，暂不下结论。"
                         "当样本不足时，按普通任务对待，别过度自信也别过度保守。")
            continue
        pct = lambda x: f"{round(x * 100)}%"                  # noqa: E731
        lines.append(
            f"- {label}：{m['n']} 次；一次通过率 {pct(m['pass_rate'])}，"
            f"平均 {m['avg_steps']} 步；步数到顶率 {pct(m['maxed_rate'])}，"
            f"空转率 {pct(m['idle_rate'])}。")
        if m["maxed_rate"] >= 0.4:
            lines.append(f"  ⚠ 这类任务你历史上经常步数到顶：拿到任务先拆解，"
                         "第 1 步就跑命令看真实输出，不要先写一大段再验证。")
        if m["idle_rate"] >= 0.25:
            lines.append(f"  ⚠ 你历史上空转偏多：每一步必须要么 @RUN 要么交文件，"
                         "不输出实际动作就是浪费预算。")
    lines.append("边界之外的活（历史到顶率高的任务类型）建议：拆成更小的片，"
                 "或直接说明需要外部协助 —— 如实申报比假装能干省得多。")
    return "\n".join(lines)
