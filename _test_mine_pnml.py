#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端验证 mine_pnml.py：生成合成日志（.csv + .xes），跑通全流程并检查输出。"""
import subprocess
import sys
from datetime import datetime, timedelta

import pandas as pd
import pm4py

CASE = "case:concept:name"
ACT = "concept:name"
TS = "time:timestamp"
LC = "lifecycle:transition"


def build_log():
    """构造带 lifecycle 的合成日志：
    - 主流变体 A->B->C（闭环）
    - 偏差变体 A->B->D（闭环）
    - 长尾变体 A->X（极少）
    - 若干未闭环（末尾 activity 只有 start 无 complete）的残缺轨迹
    """
    rows = []
    base = datetime(2024, 1, 1, 8, 0, 0)

    def add_case(cid, acts, closed=True):
        t = base + timedelta(minutes=len(rows))
        for i, a in enumerate(acts):
            rows.append((cid, a, "start", t))
            t += timedelta(minutes=1)
            # 若轨迹闭环，则每个 activity 都有 complete；未闭环则最后一个 activity 缺 complete
            if closed or i < len(acts) - 1:
                rows.append((cid, a, "complete", t))
                t += timedelta(minutes=1)

    # 60 条主流，30 条偏差，1 条长尾（1/91 ≈ 1.1% < 1.5%）
    for i in range(60):
        add_case(f"c{i:03d}", ["A", "B", "C"])
    for i in range(60, 90):
        add_case(f"c{i:03d}", ["A", "B", "D"])
    add_case("c990", ["A", "X"])          # 长尾变体
    # 6 条未闭环残缺轨迹（末尾缺 complete）
    for i in range(100, 106):
        add_case(f"c{i:03d}", ["A", "B", "C"], closed=False)

    df = pd.DataFrame(rows, columns=[CASE, ACT, LC, TS])
    df[TS] = pd.to_datetime(df[TS])
    return df


def main():
    df = build_log()
    print(f"合成日志: {df[CASE].nunique()} 条轨迹, {len(df)} 个事件")

    # 写 CSV
    df.to_csv("_test_log.csv", index=False)
    # 转 XES
    dlog = pm4py.format_dataframe(df, case_id=CASE, activity_key=ACT, timestamp_key=TS)
    pm4py.write_xes(pm4py.convert_to_event_log(dlog), "_test_log.xes")

    py = sys.executable
    for src, out in [("_test_log.csv", "_out_csv.pnml"), ("_test_log.xes", "_out_xes.pnml")]:
        print(f"\n===== 运行 mine_pnml.py on {src} =====")
        subprocess.run(
            [py, "mine_pnml.py", src, "-o", out, "--seed", "42"],
            check=True,
        )
        txt = open(out, encoding="utf-8").read()
        # 校验: PNML 结构 + 初始/结束标识是否写入
        checks = [
            ("<pnml" in txt, "含 <pnml 根节点"),
            ("<initialMarking>" in txt, "含初始标识 <initialMarking>"),
            ("<finalmarkings>" in txt, "含结束标识 <finalmarkings>"),
            ("<transition" in txt, "含 transition"),
            ("<place" in txt, "含 place"),
        ]
        for ok, label in checks:
            status = "OK " if ok else "FAIL"
            print(f"  [{status}] {label}")
        assert all(ok for ok, _ in checks), f"{out} 校验未通过"


if __name__ == "__main__":
    main()
