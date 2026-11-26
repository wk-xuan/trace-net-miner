#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
事件日志 -> Petri 网(PNML) 流程挖掘流水线。

通过 .xes / .csv 事件日志，挖掘出带有初始/结束标识(marking)的 Petri 网，持久化为 .pnml。

流水线步骤（对应需求 1~6）：
  1. 加载事件日志；
  2. 清洗掉未闭环的残缺轨迹，仅保留完整生命周期的轨迹
     （--closure-mode 可选 lifecycle / boundary / containment / auto / none，
       也可用 --preset 直接套用内置日志语义）；
  3. 以案例 ID 为粒度随机抽取 80% 完整轨迹作为训练数据池；
  4. 统计训练池内所有轨迹变体的发生频率，删除占比 < variant_threshold 的长尾变体；
  5. 输入带降噪参数 noise_threshold 的 Inductive Miner(IMf)，生成健全 Petri 网 + 初始/结束标识；
  6. 调用 pm4py.write_pnml 持久化为 .pnml 文件。

使用示例：
  python mine_pnml.py data/event_log.xes -o out/model.pnml --noise-threshold 0.1
  python mine_pnml.py data/event_log.csv -o out/model.pnml --case-id case_id \
      --activity activity --timestamp timestamp --variant-threshold 0.015
"""

import argparse
import random
from pathlib import Path

import pandas as pd
import pm4py

# XES 标准列名默认值
DEFAULT_CASE_ID = "case:concept:name"
DEFAULT_ACTIVITY = "concept:name"
DEFAULT_TIMESTAMP = "time:timestamp"
DEFAULT_LIFECYCLE = "lifecycle:transition"

# 闭环判定的默认生命周期值 / 活动名（无 lifecycle 列时回退）
DEFAULT_START_LIFECYCLE = ("start",)
DEFAULT_END_LIFECYCLE = ("complete",)

# 闭环判定方式
CLOSURE_MODES = ("auto", "lifecycle", "boundary", "containment", "none")

# 长尾变体删除阈值默认值（需求 4）
DEFAULT_VARIANT_THRESHOLD = 0.015

# 内置预设：把「日志语义」（唯一/多路起始活动 + 多终态集合）固化下来。
# 依据是对 BPIC17 全量 1,202,267 事件 / 31,509 条轨迹的实测（见 README「关键判定逻辑约定」）。
# 注意：BPIC17 的 lifecycle:transition 无法表达案例生命周期，只能靠活动名 + case.id 判定。
PRESETS = {
    # Application 子日志：起始唯一 A_Create Application；
    # 终态 4 个中 A_Pending / A_Cancelled / A_Denied 只出现在末位（纯终态），
    # A_Complete 绝大多数情况是中间态、仅 53 条轨迹以它收尾（仍属正常闭环）。
    # 以 A_Incomplete / A_Validating 收尾的 45 条是「未走出决定」的残缺轨迹，应剔除。
    "bpic17a": {
        "case_id": ["case_id", "case:concept:name"],
        "closure_mode": "boundary",
        "start_activities": ["A_Create Application"],
        "end_activities": ["A_Pending", "A_Cancelled", "A_Denied", "A_Complete"],
    },
    # Offer 子日志：起始唯一 O_Create Offer；
    # O_Accepted / O_Cancelled / O_Refused 是纯终态；O_Returned 虽多为中间态但
    # 33 条轨迹以它收尾（退回后未再流转）也算闭环；
    # 以 O_Sent (mail and online) / O_Sent (online only) 收尾的 63 条是「已发出、未答复」，剔除。
    "bpic17o": {
        "case_id": ["case_id", "case:concept:name"],
        "closure_mode": "boundary",
        "start_activities": ["O_Create Offer"],
        "end_activities": ["O_Accepted", "O_Cancelled", "O_Refused", "O_Returned"],
    },
    # Workflow 子日志：W_* 是任务级生命周期（首事件恒为 schedule），
    # 单看 W 子日志不含任何案例闭环信息 —— 不做清洗（显式 none）。
    "bpic17w": {
        "case_id": ["case_id", "case:concept:name"],
        "closure_mode": "none",
        "start_activities": None,
        "end_activities": None,
    },
    # BPIC17 全量日志（BPIC2017.xes，A + O + W 三域合并，31,509 条轨迹 / 1,202,267 事件 / 26 活动）。
    # 关键差异：全量日志里 W_* 任务事件常常拖在 A 终态之后，轨迹边界 ≠ 案例边界 ——
    #   首事件唯一是 A_Create Application（31,509/31,509）；
    #   末事件被 W 事件主导（W_Validate application 12,662 / W_Call after offers 9,457 …），
    #   用 boundary（末事件命中终态集）只保留 ~2 条，几乎清空。
    # 故用 containment：首活动命中起始集 + 案例内出现过 A 终态（不要求位于末位），
    # 语义是「申请子流程已走到决定」，保留 31,509 / 31,509（所有案例都含 A 终态）。
    # 变体分布极其平坦（15,930 变体 / 31,509 轨迹，最大变体 3.35%），默认 1.5% 阈值
    # 只保留 3 个变体 / 2,811 条（8.9%），会丢失绝大多数流程结构 → 预设关闭长尾删除（阈值 0）。
    "bpic17full": {
        "closure_mode": "containment",
        "start_activities": ["A_Create Application"],
        "end_activities": ["A_Pending", "A_Cancelled", "A_Denied", "A_Complete"],
        "variant_threshold": 0.0,
    },
    # Sepsis（Mannhardt）：1,050 条轨迹 / 15,214 事件 / 16 个活动。
    # 与 BPIC17 一样 lifecycle:transition 恒为 complete（无判别力），且**首活动不唯一**：
    # ER Registration 出现在 1050/1050 个案例中，但只有 995 条以它开头
    # （55 条有化验项时间戳早于登记）→ 起始用「案例内出现」而非「必须首位」。
    # 终态取真正的「有结局」活动：Release A~E（出院去向）+ Return ER（返回急诊）。
    # 其余 273 条以 IV Antibiotics / ER Sepsis Triage / 化验项 / Admission NC 收尾，
    # 属治疗中途记录截止的残缺轨迹。
    # 变体分布极平（全量 846 变体/1050 轨迹，最大变体 3.33%；闭环后 728 变体/777 轨迹，
    # 最大变体仅 0.64%），任何 ≥0.7% 的阈值都会清空日志 → 预设关闭长尾删除（阈值 0）。
    "sepsis": {
        "closure_mode": "boundary",
        "start_anywhere": True,
        "start_activities": ["ER Registration"],
        "end_activities": ["Release A", "Release B", "Release C", "Release D",
                           "Release E", "Return ER"],
        "variant_threshold": 0.0,
    },
    # Helpdesk（EventData/Helpdesk/helpdesk.csv）：3,804 条轨迹 / 13,710 事件 / ActivityID ∈ 1..9。
    # 只有 CaseID / ActivityID / CompleteTimestamp 三列，**没有 lifecycle 列**，
    # 且 CaseID、ActivityID 都是整数（预设一并固定列名）。
    #
    # 与 BPIC17 恰好相反，这份日志是「终态唯一、起始多路」：
    #   * **3,804 / 3,804 条轨迹都以 ActivityID=6 收尾**（唯一终态）；
    #   * 起始活动有 6 种：1 (3,644)、3 (108)、8 (48)、6 (2)、2 (1)、9 (1)。
    # ActivityID=1 出现在 3,749 / 3,804 个案例中；剩余 55 条完全不含 1
    # （如 ['8','9','6']、['8','6']、['3','8','6']），记录是从「已处理/已解决」阶段才开始，
    # 缺了受理环节 → 判为残缺轨迹剔除。故起始用「案例内出现」而非「必须首位」。
    #
    # 变体分布有明确头部（154 个变体，最大变体 2,173 条 = 57.1%），默认阈值 1.5% 合理
    # （保留 7 个变体 / 3,197 条轨迹），故预设不覆盖 variant_threshold。
    "helpdesk": {
        "case_id": ["CaseID", "case:concept:name"],
        "activity": ["ActivityID", "concept:name"],
        "timestamp": ["CompleteTimestamp", "time:timestamp"],
        "closure_mode": "boundary",
        "start_anywhere": True,
        "start_activities": ["1"],
        "end_activities": ["6"],
    },
    # BPIC20 PermitLog（旅行许可申请）：7,065 条轨迹 / 86,581 事件 / 50 个活动 / **无 lifecycle 列**。
    # 起始活动不总在首位：'Permit SUBMITTED by EMPLOYEE' 出现在 7,050/7,065 个案例中，
    # 但只有 6,319 条以它开头 —— 734 条把 Start trip / End trip 排在前面
    # （差旅事件的业务时间早于行政审批时间戳），12 条以 'Permit SAVED by EMPLOYEE' 开头（从未提交）。
    # 终态 = 有结局的 15 种活动：Payment Handled（成功结案）+ 各级 Permit/Declaration REJECTED*（驳回结案）。
    # 其余 1,491 条以 Send Reminder(991) / End trip(453) / Declaration SAVED by EMPLOYEE(28) /
    # Permit FINAL_APPROVED by SUPERVISOR(14) / Permit SAVED by EMPLOYEE(4) / Request Payment(1) 收尾，
    # 都是「记录停在等待员工提交声明的环节」，判为未闭环。
    "bpic20permit": {
        "closure_mode": "boundary",
        "start_anywhere": True,
        "start_activities": ["Permit SUBMITTED by EMPLOYEE"],
        "end_activities": [
            "Payment Handled",
            "Permit REJECTED by ADMINISTRATION",
            "Permit REJECTED by BUDGET OWNER",
            "Permit REJECTED by DIRECTOR",
            "Permit REJECTED by EMPLOYEE",
            "Permit REJECTED by MISSING",
            "Permit REJECTED by PRE_APPROVER",
            "Permit REJECTED by SUPERVISOR",
            "Declaration REJECTED by ADMINISTRATION",
            "Declaration REJECTED by BUDGET OWNER",
            "Declaration REJECTED by DIRECTOR",
            "Declaration REJECTED by EMPLOYEE",
            "Declaration REJECTED by MISSING",
            "Declaration REJECTED by PRE_APPROVER",
            "Declaration REJECTED by SUPERVISOR",
        ],
    },
}


def as_label_column(series):
    """把数值型 ID 列转成字符串标签列（整数不带小数尾），使 pm4py 能接受。

    pm4py 要求 DataFrame 里至少有两列 dtype 含 "str"/"obj" 的列（案例 ID 与活动）。
    helpdesk.csv 的 `CaseID`、`ActivityID` 都是 int64，直接传给 pm4py.get_variants 会抛
    「the dataframe should (at least) contain a column of type string for the case identifier
    and a column of type string for the activity.」
    """
    if pd.api.types.is_string_dtype(series):
        return series
    if pd.api.types.is_numeric_dtype(series):
        nonnull = series.dropna()
        if len(nonnull) and bool((nonnull % 1 == 0).all()):
            return series.astype("Int64").astype("string")  # 1.0 -> "1"，缺失 -> <NA>
    return series.astype("string")


def resolve_column(explicit, candidates, columns, default):
    """解析列名：显式指定 > 预设候选中「文件中实际存在的第一个」> 默认值。"""
    if explicit:
        return explicit
    for cand in candidates or ():
        if cand in columns:
            return cand
    return default


def load_log(path, case_id_key, activity_key, timestamp_key, candidates=None):
    """加载 .xes / .csv 为统一的 DataFrame 事件日志。

    case_id_key / activity_key / timestamp_key 为显式指定的列名（None = 未指定）；
    candidates 来自 --preset，形如 {"case_id": [...], "activity": [...], "timestamp": [...]}，
    按顺序取文件中实际存在的第一个，从而让同一预设既适配 .csv 也适配 .xes。

    返回 (df, 实际使用的列名字典)。
    """
    suffix = Path(path).suffix.lower()
    if suffix == ".xes":
        df = pm4py.convert_to_dataframe(pm4py.read_xes(str(path)))
    elif suffix == ".csv":
        raw = pd.read_csv(path)
        df = None
    else:
        raise ValueError(f"不支持的文件类型: {suffix!r}（仅支持 .xes / .csv）")

    columns = set(df.columns) if df is not None else set(raw.columns)
    candidates = candidates or {}
    resolved = {
        "case_id": resolve_column(case_id_key, candidates.get("case_id"),
                                  columns, DEFAULT_CASE_ID),
        "activity": resolve_column(activity_key, candidates.get("activity"),
                                   columns, DEFAULT_ACTIVITY),
        "timestamp": resolve_column(timestamp_key, candidates.get("timestamp"),
                                    columns, DEFAULT_TIMESTAMP),
    }

    if df is None:  # CSV 分支
        missing = [k for k in resolved.values() if k not in columns]
        if missing:
            raise ValueError(
                f"CSV {Path(path).name} 缺少列 {missing}；实际列为 {sorted(columns)}。\n"
                "  请用 --case-id/--activity/--timestamp 指定列名，或使用对应的 --preset "
                f"（可用预设: {'、'.join(sorted(PRESETS))}）。"
            )
        df = pm4py.format_dataframe(
            raw,
            case_id=resolved["case_id"],
            activity_key=resolved["activity"],
            timestamp_key=resolved["timestamp"],
        )

    if resolved["timestamp"] not in df.columns:
        raise ValueError(f"日志缺少时间戳列: {resolved['timestamp']!r}")
    df[resolved["timestamp"]] = pd.to_datetime(df[resolved["timestamp"]], errors="coerce")

    # 案例 ID / 活动列统一成字符串标签（pm4py 的硬性要求）
    for key in (resolved["case_id"], resolved["activity"]):
        if key in df.columns:
            df[key] = as_label_column(df[key])
    return df, resolved


def casefold_set(values):
    """把 lifecycle 取值集合归一化为「小写 + 去空白」集合。

    lifecycle:transition 的大小写不统一（BPIC17 用 `ate_abort`/`suspend`，部分日志用
    `ATE_ABORT`/`SUSPEND`），比较前必须归一化。
    """
    return {str(v).strip().lower() for v in (values or [])}


def suggest_preset(first_act, last_act, all_activities, end_coverage=0.5):
    """若日志与某预设吻合，返回该预设名；否则返回 None。

    吻合条件：预设的起始活动命中（`start_anywhere` 的预设只要求出现在日志中，
    否则要求与首事件活动集合完全一致），且末事件落在预设终态集内的占比 ≥ end_coverage。

    仅用于在报错信息里给出可操作的建议（不做任何隐式套用）。
    """
    observed_first = set(first_act.unique())
    observed_all = set(all_activities)
    observed_last = last_act.value_counts()
    total = int(observed_last.sum())
    if not total:
        return None
    for name, preset in PRESETS.items():
        starts, ends = preset.get("start_activities"), preset.get("end_activities")
        if not starts or not ends:
            continue
        if preset.get("start_anywhere"):
            if not set(starts) <= observed_all:
                continue
        elif observed_first != set(starts):
            continue
        if observed_last[observed_last.index.isin(ends)].sum() / total >= end_coverage:
            return name
    return None


def keep_complete_traces(
    df,
    case_id_key,
    activity_key,
    timestamp_key,
    lifecycle_key,
    start_lifecycle,
    end_lifecycle,
    start_activities,
    end_activities,
    closure_mode="auto",
    lifecycle_min_coverage=0.01,
    start_anywhere=False,
):
    """
    仅保留「完整生命周期 / 已闭环」的轨迹，返回 (过滤后的 df, 实际判定方式, 诊断信息)。

    closure_mode：
      - auto（默认）：先判断 lifecycle 列在本日志上是否有「判别力」，有则用 lifecycle 判定；
                      没有则回退到活动名边界判定；两者都不可用则**报错**（不再静默保留全部）。
      - lifecycle   ：强制「首事件 lifecycle ∈ start 集 且 末事件 lifecycle ∈ end 集」。
      - boundary    ：活动名边界判定「起始活动命中 且 末活动 ∈ 结束集」。
      - containment ：活动名包含式判定「起始活动命中 且 案例内出现过结束活动（不要求位于末位）」。
      - none        ：不判定，原样保留全部轨迹（必须显式声明，会告警）。

    start_anywhere（--start-anywhere）：
      True 时起始活动只需**在案例内出现过**，不要求位于首位。
      适用于 Sepsis 这类「起始活动确实存在、但部分案例的化验项时间戳早于登记」的日志。

    lifecycle 的「判别力」门槛 lifecycle_min_coverage：
      要求「首事件的 lifecycle 落在 start 集中的轨迹占比」与「末事件落在 end 集中的轨迹占比」
      都 ≥ 门槛，否则视为该列在本日志上无判别力而回退。

      这道门槛是为 BPIC17 这类日志准备的：
        * A(Application) / O(Offer) 子日志里 lifecycle:transition **恒为 complete**，
          既不出现 start 也没有判别力；
        * W(Workflow) 子日志里 lifecycle 是**任务级**生命周期
          （suspend/schedule/start/resume/ate_abort/complete/withdraw，全小写），
          首事件永远是 schedule、`start` 出现在首事件的比例是 0，末事件只有 18.6% 是 complete；
        * 全量日志里 W 事件常常拖在 A 终态之后，**轨迹边界 ≠ 案例边界**，
          必须用 containment 才能正确表达「申请已闭环」。
    """
    start_lc = casefold_set(start_lifecycle)
    end_lc = casefold_set(end_lifecycle)
    start_acts = set(start_activities or ())
    end_acts = set(end_activities or ())
    has_acts = bool(start_acts and end_acts)

    # 以时间戳排序，取每条轨迹的首/末事件
    g = df.sort_values([case_id_key, timestamp_key]).groupby(case_id_key)
    n_cases = int(g.ngroups)

    lc_available = lifecycle_key in df.columns
    lc_start_cov = lc_end_cov = 0.0
    first_lc = last_lc = first_act = last_act = None
    if n_cases:
        first_act = g[activity_key].first()
        last_act = g[activity_key].last()
        if lc_available:
            first_lc = g[lifecycle_key].first().astype("string").str.strip().str.lower()
            last_lc = g[lifecycle_key].last().astype("string").str.strip().str.lower()
            lc_start_cov = float(first_lc.isin(start_lc).mean())
            lc_end_cov = float(last_lc.isin(end_lc).mean())
    else:
        raise ValueError("日志中没有任何轨迹（案例数为 0），无法进行闭环清洗。")

    lc_viable = bool(
        lc_available
        and n_cases
        and start_lc
        and end_lc
        and lc_start_cov >= lifecycle_min_coverage
        and lc_end_cov >= lifecycle_min_coverage
    )

    mode, reason = closure_mode, ""
    if mode == "auto":
        if lc_viable:
            mode = "lifecycle"
            reason = (
                f"lifecycle 有判别力（首事件命中 start 集 {lc_start_cov:.1%}、"
                f"末事件命中 end 集 {lc_end_cov:.1%}，门槛 {lifecycle_min_coverage:.1%}）"
            )
        elif has_acts:
            mode = "boundary"
            reason = (
                f"lifecycle 无判别力（首事件命中 {lc_start_cov:.1%}、末事件命中 {lc_end_cov:.1%}，"
                f"低于门槛 {lifecycle_min_coverage:.1%}）→ 回退活动名判定"
            )
        else:
            mode = "undecided"
            reason = "lifecycle 无判别力，且未提供 --start-activities/--end-activities"

    info = {
        "total": n_cases,
        "lc_available": lc_available,
        "lc_start_coverage": lc_start_cov,
        "lc_end_coverage": lc_end_cov,
        "lc_viable": lc_viable,
        "reason": reason,
    }

    if mode == "none":
        print("[warn] --closure-mode none：跳过闭环清洗，保留全部轨迹（结果可能包含未闭环残缺轨迹）。")
        info["kept"] = n_cases
        return df, "none", info

    if mode == "undecided":
        hint = suggest_preset(first_act, last_act, df[activity_key].unique())
        raise ValueError(
            "无法判定轨迹闭环：lifecycle 在本日志上没有判别力，且未提供 "
            "--start-activities/--end-activities。\n"
            f"  日志实际首事件活动 top5: {first_act.value_counts().head(5).to_dict()}\n"
            f"  日志实际末事件活动 top5: {last_act.value_counts().head(5).to_dict()}\n"
            f"  lifecycle 列取值: "
            f"{sorted(casefold_set(df[lifecycle_key].dropna().unique())) if lc_available else '（日志无该列）'}\n"
            f"  首事件命中 --start-lifecycle 的比例: {lc_start_cov:.2%}\n"
            f"  末事件命中 --end-lifecycle 的比例: {lc_end_cov:.2%}\n"
            + (f"  ★ 本日志与内置预设 {hint!r} 吻合，直接加 --preset {hint} 即可。\n" if hint else "")
            + "  可用做法：① 提供 --start-activities/--end-activities 走活动名判定；"
            "② 终止活动不一定在末位（如 BPIC17 全量日志中 W 事件拖在 A 终态之后）时加 "
            "--closure-mode containment；③ 确实不清洗时显式用 --closure-mode none。"
        )

    if mode == "lifecycle":
        if not lc_available:
            raise ValueError(f"--closure-mode lifecycle 需要日志包含 lifecycle 列 {lifecycle_key!r}")
        if not (start_lc and end_lc):
            raise ValueError("--closure-mode lifecycle 需要非空的 --start-lifecycle/--end-lifecycle")
        mask = first_lc.isin(start_lc) & last_lc.isin(end_lc)
    else:  # boundary / containment
        if not has_acts:
            raise ValueError(
                f"--closure-mode {mode} 需要同时提供 --start-activities 与 --end-activities"
            )
        if start_anywhere:
            # 起始活动只需在案例内出现过
            start_cases = pd.Index(
                df.loc[df[activity_key].isin(start_acts), case_id_key].unique()
            )
            start_ok = pd.Series(first_act.index.isin(start_cases), index=first_act.index)
        else:
            start_ok = first_act.isin(start_acts)

        if mode == "boundary":
            mask = start_ok & last_act.isin(end_acts)
        else:  # containment：结束活动不要求在末位
            end_cases = pd.Index(
                df.loc[df[activity_key].isin(end_acts), case_id_key].unique()
            )
            mask = start_ok & start_ok.index.isin(end_cases)

    keep_cases = mask[mask].index
    info["kept"] = int(len(keep_cases))
    return df[df[case_id_key].isin(keep_cases)], mode, info


def sample_cases(df, case_id_key, ratio, seed):
    """按案例 ID 随机抽取 ratio 比例的轨迹作为训练数据池。"""
    case_ids = list(df[case_id_key].unique())
    if ratio >= 1.0:
        return df, len(case_ids)
    if not case_ids:  # 上游已清空，避免 rng.sample 抛 ValueError
        return df, 0
    rng = random.Random(seed)
    n = max(1, int(round(len(case_ids) * ratio)))
    sampled = set(rng.sample(case_ids, n))
    return df[df[case_id_key].isin(sampled)], n


def filter_long_tail_variants(df, case_id_key, activity_key, timestamp_key, min_proportion):
    """
    统计轨迹变体频率，删除占比 < min_proportion 的长尾变体（物理删除对应案例）。

    变体 = 「按 [案例 ID, 时间戳] 排序后的活动名序列」，频率统计复用 pm4py.get_variants
    （pm4py 内部同样按 [case_id, timestamp] 排序）。

    ⚠️ 排序键必须带上 case_id：若只按 timestamp 全局排序，同一时刻的事件会跨案例交错，
    且 pandas 默认 quicksort 不稳定，得到的变体序列与 pm4py 不一致 ——
    实测在 Sepsis（1,050 条轨迹）上有 675 条轨迹因此对不上 pm4py 的变体集合而被误删。
    这里额外做一致性校验，杜绝该类静默误删。
    """
    variants = pm4py.get_variants(
        df, activity_key=activity_key, timestamp_key=timestamp_key, case_id_key=case_id_key
    )
    total = sum(variants.values())
    keep_variants = {v for v, c in variants.items() if c / total >= min_proportion}

    # 案例 -> 变体 映射（排序键与 pm4py 保持一致），用于定位要删的案例
    case_variant = (
        df.sort_values([case_id_key, timestamp_key], kind="stable")
        .groupby(case_id_key, sort=False)[activity_key]
        .apply(tuple)
    )
    missing = ~case_variant.isin(variants.keys())
    if missing.any():
        raise ValueError(
            f"变体定义不一致：{int(missing.sum())} / {len(case_variant)} 条轨迹的变体不在 "
            "pm4py.get_variants 的结果中，继续执行会误删这些轨迹。"
        )
    keep_cases = case_variant[case_variant.isin(keep_variants)].index

    return df[df[case_id_key].isin(keep_cases)], variants, keep_variants


def parse_list_arg(value):
    """把 'a,b,c' 解析为去空的列表。"""
    if value is None:
        return None
    items = [s.strip() for s in value.split(",") if s.strip()]
    return items or None


def main():
    ap = argparse.ArgumentParser(description="事件日志 -> 带 marking 的 Petri 网(.pnml)")
    ap.add_argument("input", help="输入事件日志路径（.xes 或 .csv）")
    ap.add_argument("-o", "--output", help="输出 .pnml 路径（默认：输入文件名 + .pnml）")
    ap.add_argument("--case-id", default=None, help=f"案例 ID 列名（默认 {DEFAULT_CASE_ID}）")
    ap.add_argument("--activity", default=None, help=f"活动列名（默认 {DEFAULT_ACTIVITY}）")
    ap.add_argument("--timestamp", default=None, help=f"时间戳列名（默认 {DEFAULT_TIMESTAMP}）")
    ap.add_argument("--lifecycle", default=None, help=f"生命周期列名（默认 {DEFAULT_LIFECYCLE}）")
    ap.add_argument("--start-lifecycle", default=",".join(DEFAULT_START_LIFECYCLE),
                    help="闭环起始 lifecycle 值，逗号分隔（默认 %(default)s）")
    ap.add_argument("--end-lifecycle", default=",".join(DEFAULT_END_LIFECYCLE),
                    help="闭环结束 lifecycle 值，逗号分隔（默认 %(default)s）")
    ap.add_argument("--start-activities", default=None,
                    help="闭环起始活动名，逗号分隔（lifecycle 无判别力时回退使用）")
    ap.add_argument("--end-activities", default=None,
                    help="闭环结束活动名，逗号分隔（lifecycle 无判别力时回退使用）")
    ap.add_argument("--start-anywhere", action="store_true", default=None,
                    help="起始活动只需在案例内出现过，不要求位于首位"
                         "（适用于 Sepsis 这类部分案例的化验项时间戳早于登记活动的日志）")
    ap.add_argument("--preset", choices=sorted(PRESETS), default=None,
                    help="内置日志语义预设（自动填好起始/终态活动集合与闭环判定方式，"
                         "常见于 EventData 目录）："
                         + "、".join(sorted(PRESETS))
                         + "。显式传入的参数优先于预设")
    ap.add_argument("--closure-mode", choices=CLOSURE_MODES, default=None,
                    help="闭环判定方式（默认 auto）：auto=lifecycle 有判别力则用 lifecycle，"
                         "否则回退活动名边界；lifecycle=首/末事件 lifecycle 判定；"
                         "boundary=首/末活动名判定；containment=首活动命中起始集且案例内出现过结束活动；"
                         "none=不清洗（保留全部）")
    ap.add_argument("--lifecycle-min-coverage", type=float, default=0.01,
                    help="lifecycle 具备判别力的最低覆盖率（首事件命中 start 集、末事件命中 end 集"
                         "的轨迹占比均需 ≥ 此值，默认 %(default)s 即 1%%）")
    ap.add_argument("--sample-ratio", type=float, default=0.8,
                    help="按案例 ID 采样比例（默认 %(default)s）")
    ap.add_argument("--variant-threshold", type=float, default=None,
                    help="长尾变体删除阈值（占比低于此值删除，默认 0.015 即 1.5%%；"
                         "设为 0 则保留全部变体。变体分布平坦的日志（如 Sepsis）必须调低或置 0）")
    ap.add_argument("--noise-threshold", type=float, default=0.1,
                    help="Inductive Miner 降噪参数（建议 0.1~0.2，默认 %(default)s）")
    ap.add_argument("--seed", type=int, default=42, help="随机种子（默认 %(default)s）")
    args = ap.parse_args()

    input_path = Path(args.input)
    output_path = Path(args.output) if args.output else input_path.with_suffix(".pnml")

    # ---- 0. 解析预设与列名（预设只填「未显式指定」的项，命令行参数始终优先）----
    preset = PRESETS.get(args.preset, {})
    closure_mode = args.closure_mode or preset.get("closure_mode") or "auto"
    start_acts = parse_list_arg(args.start_activities) or preset.get("start_activities")
    end_acts = parse_list_arg(args.end_activities) or preset.get("end_activities")
    start_anywhere = (
        args.start_anywhere if args.start_anywhere is not None
        else bool(preset.get("start_anywhere", False))
    )
    variant_threshold = (
        args.variant_threshold if args.variant_threshold is not None
        else preset.get("variant_threshold", DEFAULT_VARIANT_THRESHOLD)
    )

    # ---- 1. 加载日志 ----
    df, columns = load_log(
        input_path, args.case_id, args.activity, args.timestamp,
        candidates={k: preset.get(k) for k in ("case_id", "activity", "timestamp")},
    )
    case_id_key = columns["case_id"]
    activity_key = columns["activity"]
    timestamp_key = columns["timestamp"]
    lifecycle_key = args.lifecycle or preset.get("lifecycle") or DEFAULT_LIFECYCLE
    n_total = df[case_id_key].nunique()
    print(f"[1] 加载日志: {n_total} 条轨迹, {len(df)} 个事件")

    # ---- 2. 清洗未闭环轨迹 ----
    if args.preset:
        print(
            f"[2a] 预设 {args.preset}: case_id={case_id_key}, activity={activity_key}, "
            f"timestamp={timestamp_key}\n"
            f"     闭环方式={closure_mode}, 起始活动={start_acts or '—'}"
            f"{'（案例内出现即可）' if start_anywhere and start_acts else ''}, "
            f"结束活动={end_acts or '—'}, 变体阈值={variant_threshold:.3%}"
        )
    df, method, closure_info = keep_complete_traces(
        df,
        case_id_key,
        activity_key,
        timestamp_key,
        lifecycle_key,
        parse_list_arg(args.start_lifecycle),
        parse_list_arg(args.end_lifecycle),
        start_acts,
        end_acts,
        closure_mode=closure_mode,
        lifecycle_min_coverage=args.lifecycle_min_coverage,
        start_anywhere=start_anywhere,
    )
    n_complete = df[case_id_key].nunique()
    print(
        f"[2] 闭环清洗（方式: {method}）: 保留 {n_complete} / {n_total} 条轨迹"
        + (f"  [{closure_info['reason']}]" if closure_info["reason"] else "")
    )
    if n_complete == 0:
        raise SystemExit(
            "[error] 闭环清洗后轨迹数为 0，请调整 --closure-mode / 起始结束活动名 / "
            "--start-lifecycle / --end-lifecycle 后重试。"
        )
    if n_total and n_complete / n_total < 0.01:
        print(
            f"[warn] 闭环清洗后仅保留 {n_complete / n_total:.2%} 的轨迹（{n_complete}/{n_total}），"
            "请确认 --closure-mode 与起始/结束活动名是否符合该日志的闭环语义"
            "（终止活动不在末位时改用 --closure-mode containment）。"
        )

    # ---- 3. 采样 80% 训练数据池 ----
    df, n_sampled = sample_cases(df, case_id_key, args.sample_ratio, args.seed)
    print(f"[3] 采样训练池（比例 {args.sample_ratio}）: {n_sampled} 条轨迹")

    # ---- 4. 删除长尾变体 ----
    df, variants, keep_variants = filter_long_tail_variants(
        df, case_id_key, activity_key, timestamp_key, variant_threshold
    )
    n_final = df[case_id_key].nunique()
    print(
        f"[4] 长尾变体清洗（阈值 {variant_threshold:.3%}）: "
        f"{len(keep_variants)}/{len(variants)} 个变体保留, "
        f"{n_sampled - n_final} 条轨迹被删除, 剩余 {n_final} 条"
    )
    if n_final == 0:
        raise SystemExit(
            f"[error] 长尾变体清洗后轨迹数为 0（阈值 {variant_threshold:.3%} 高于本日志的最大变体占比）。\n"
            f"        本日志共 {len(variants)} 个变体，最高频变体占训练池 "
            f"{max(variants.values()) / max(sum(variants.values()), 1):.3%}。\n"
            "        请降低 --variant-threshold（如 0.002）或设为 0 关闭该步骤后重试。"
        )
    if n_sampled and n_final / n_sampled < 0.05:
        print(
            f"[warn] 长尾变体清洗后仅保留 {n_final / n_sampled:.2%} 的训练池"
            f"（{n_final}/{n_sampled}），变体分布很可能过于平坦，"
            "建议降低 --variant-threshold 或设为 0。"
        )

    # ---- 5. Inductive Miner (IMf) 挖掘 ----
    net, im, fm = pm4py.discover_petri_net_inductive(
        df,
        noise_threshold=args.noise_threshold,
        activity_key=activity_key,
        timestamp_key=timestamp_key,
        case_id_key=case_id_key,
    )
    n_places = len(net.places)
    n_trans = len(net.transitions)
    n_arcs = len(net.arcs)
    print(
        f"[5] Inductive Miner（noise_threshold={args.noise_threshold}）: "
        f"{n_places} 个库所, {n_trans} 个变迁, {n_arcs} 条弧"
    )
    print(f"    初始标识: {sorted(im, key=lambda p: str(p.name))}")
    print(f"    结束标识: {sorted(fm, key=lambda p: str(p.name))}")

    # ---- 6. 导出 PNML ----
    output_path.parent.mkdir(parents=True, exist_ok=True)
    pm4py.write_pnml(net, im, fm, str(output_path))
    print(f"[6] 已导出: {output_path}")


if __name__ == "__main__":
    main()
