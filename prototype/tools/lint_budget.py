"""lint 豁免预算门禁（CI 版）——评审 2026-12-03 #1 的落地钉子。

**为什么要在 CI 里**：本地自检网（checks/）不入库，靠人记得跑；
「BLE001 不得增加」这种门禁必须长在流水线上，否则三个月后又涨回 1015。

口径与 checks/check_lint_budget.py 一致（core/ + prototype 顶层）：
  BLE001    —— 屏蔽「捕获过宽」的豁免数
  noqa      —— 全部豁免数
  bare_pass —— except Exception 后直接 pass 的处数
  unexplained —— 裸 pass 里**没写明「兜底：」理由**的处数（新增即红）

退出码：0 = 在基线内；1 = 超基线或出现无理由的静默。
基线冻结于 2026-12-03；削减后请同步改下面的数字，并在 commit 里写清削掉了什么。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # prototype/

BASE_BLE001 = 1015
BASE_NOQA = 1063
BASE_BARE_PASS = 21
BASE_UNEXPLAINED = 0

RE_BLE = re.compile(r"noqa:\s*BLE001\b")
RE_NOQA = re.compile(r"noqa:")
RE_EXC = re.compile(r"^\s*except Exception[^:]*:\s*$")
RE_REASON = re.compile(r"兜底[：:]")


def measure() -> dict[str, int]:
    ble = noq = exc = unexplained = 0
    files = sorted((ROOT / "core").glob("*.py")) + sorted(ROOT.glob("*.py"))
    for f in files:
        text = f.read_text(encoding="utf-8", errors="replace")
        ble += len(RE_BLE.findall(text))
        noq += len(RE_NOQA.findall(text))
        lines = text.splitlines()
        for i, ln in enumerate(lines):
            if RE_EXC.match(ln):
                j = i + 1
                while j < len(lines) and (not lines[j].strip()
                                          or lines[j].strip().startswith("#")):
                    j += 1
                if j < len(lines) and lines[j].strip() == "pass":
                    exc += 1
                    ctx = " ".join(lines[max(0, j - 3): j + 1])
                    if not RE_REASON.search(ctx):
                        unexplained += 1
                        print(f"  ! 无理由的裸 pass：{f.relative_to(ROOT)}:{j+1}")
    return {"ble001": ble, "noqa": noq, "bare_pass": exc, "unexplained": unexplained}


def main() -> int:
    cur = measure()
    print(f"当前: BLE001={cur['ble001']} noqa={cur['noqa']} "
          f"bare_pass={cur['bare_pass']} 无理由裸pass={cur['unexplained']}")
    print(f"基线: BLE001={BASE_BLE001} noqa={BASE_NOQA} "
          f"bare_pass={BASE_BARE_PASS} 无理由裸pass={BASE_UNEXPLAINED}")
    bad: list[str] = []
    if cur["ble001"] > BASE_BLE001:
        bad.append(f"BLE001 超基线：{cur['ble001']} > {BASE_BLE001}")
    if cur["noqa"] > BASE_NOQA:
        bad.append(f"noqa 超基线：{cur['noqa']} > {BASE_NOQA}")
    if cur["bare_pass"] > BASE_BARE_PASS:
        bad.append(f"裸 pass 超基线：{cur['bare_pass']} > {BASE_BARE_PASS}")
    if cur["unexplained"] > BASE_UNEXPLAINED:
        bad.append(f"出现无理由的裸 pass：{cur['unexplained']} > {BASE_UNEXPLAINED}")
    if bad:
        print("\n[FAIL] 先冻结后削减，不许再增加：")
        for b in bad:
            print(f"  - {b}")
        return 1
    print("\n[PASS] lint 豁免在冻结基线内，且没有无理由的静默")
    return 0


if __name__ == "__main__":
    sys.exit(main())
