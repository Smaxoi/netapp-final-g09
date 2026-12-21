# -*- coding: utf-8 -*-
"""C17 統計：勝率、平均名次、平均回合數，各附標準誤與 95% 常態近似信賴區間。"""
import json, math, statistics, sys

rows = json.load(open(sys.argv[1], encoding="utf-8"))
bad = [r for r in rows if r.get("error") or r.get("rank") is None]
good = [r for r in rows if not r.get("error") and r.get("rank") is not None]


def est(values, pct=False):
    n = len(values)
    mean = statistics.fmean(values)
    se = statistics.stdev(values) / math.sqrt(n) if n > 1 else 0.0
    lo, hi = mean - 1.96 * se, mean + 1.96 * se
    f = (lambda v: "%.2f%%" % (v * 100)) if pct else (lambda v: "%.3f" % v)
    return "%s ± %s  (95%% CI %s – %s)" % (f(mean), f(se), f(lo), f(hi)), mean, se


print("局數：%d 完成、%d 失敗" % (len(good), len(bad)))
for label, vals, pct in (("勝率      ", [r["score"] for r in good], True),
                         ("平均名次  ", [float(r["rank"]) for r in good], False),
                         ("平均回合數", [float(r["turns"]) for r in good], False)):
    print("%s %s" % (label, est(vals, pct)[0]))

print()
for key, name in ((True, "先手"), (False, "後手")):
    sub = [r for r in good if r["first_mover"] is key]
    if sub:
        wins = sum(r["score"] for r in sub)
        print("%s：%d 局，勝 %.1f，勝率 %.2f%%" % (name, len(sub), wins, 100 * wins / len(sub)))

print()
print("結束原因：", {k: sum(1 for r in good if r["reason"] == k)
                   for k in sorted({r["reason"] for r in good})})
print("我方狀態：", {k: sum(1 for r in good if r["status"] == k)
                   for k in sorted({r["status"] for r in good if r["status"]})})
if bad:
    print("失敗局：", [(r["game"], r.get("error")) for r in bad])
