# TraceNet Miner

从 `.xes` / `.csv` 事件日志挖掘出**带初始/结束标识(marking)的 Petri 网**，持久化为 `.pnml`。

- 主脚本：`mine_pnml.py`
- 自测脚本：`_test_mine_pnml.py`（自动生成合成日志并跑通全流程）

使用 Python 3.10 创建环境后安装依赖。本文档的实测环境为 Python 3.10.19、pm4py 2.7.19.3 和 pandas 2.3.3。

```bash
python -m pip install "pm4py==2.7.19.3" "pandas==2.3.3"
```

> 本项目的实现修改统一登记在 [`台账.md`](台账.md)，**任何对实现的改动都必须先在台账中登记**。

---

## 流水线（对应需求 1~6）

| 步骤 | 动作 | 关键实现 |
|---|---|---|
| 1 | 加载事件日志 | `.xes` → `pm4py.read_xes` + `convert_to_dataframe`；`.csv` → `pandas.read_csv` + `pm4py.format_dataframe` |
| 2 | 清洗未闭环轨迹 | `--closure-mode` 决定判定方式：`auto` 先检验 `lifecycle:transition` 是否有**判别力**（`--lifecycle-min-coverage`），有则按 lifecycle 首/末判定，无则回退活动名判定；提供 `containment`（终止活动不在末位，如 BPIC17 全量日志） |
| 3 | 按案例 ID 采样 80% | `random.Random(seed)` 对 case ID 去重后随机抽取 |
| 4 | 删除长尾变体 | 复用 `pm4py.get_variants` 统计频率，删除占比 < 阈值 的变体及其案例 |
| 5 | Inductive Miner (IMf) | `pm4py.discover_petri_net_inductive(noise_threshold=…)`，产出健全 Petri 网 + 初始/结束标识 |
| 6 | 导出 PNML | `pm4py.write_pnml(net, im, fm, path)` |

---

## 使用示例

原始事件日志需另行获取。使用自己的 XES 或 CSV 可直接运行。复现内置预设示例时，将下载并解压的文件放到命令所示路径。

- BPIC17 全量日志：[BPI Challenge 2017](https://doi.org/10.4121/uuid:5f3067df-f10b-45da-b98b-86ae4c7a310b)。`BPIC17A`、`BPIC17O` 和 `BPIC17W` 示例使用按活动名前缀 `A_`、`O_` 和 `W_` 拆分的子日志。
- BPIC20 许可日志：[BPI Challenge 2020 Travel Permits](https://www.tf-pm.org/competitions-awards/bpi-challenge/2020)。
- Sepsis：[Sepsis Cases – Event Log](https://doi.org/10.4121/uuid:915d2bfb-7e84-49ad-a286-dc35f063a460)。
- Helpdesk：[Helpdesk](https://doi.org/10.17632/39bp3vv62t.1)。

```bash
# .xes（标准 XES 列名，无需额外参数）
python mine_pnml.py data/event_log.xes -o out/model.pnml --noise-threshold 0.1

# .csv（自定义列名）
python mine_pnml.py data/event_log.csv -o out/model.pnml \
    --case-id case_id --activity activity --timestamp timestamp \
    --noise-threshold 0.1 --variant-threshold 0.015 --seed 42

# BPIC17 Application 子日志：lifecycle 恒为 complete、起始唯一、终态多路 → 用预设
python mine_pnml.py EventData/BPIC17/BPIC17A.csv -o result/BPIC17A.pnml \
    --case-id case_id --preset bpic17a

# BPIC17 Offer 子日志
python mine_pnml.py EventData/BPIC17/BPIC17O.csv -o result/BPIC17O.pnml \
    --case-id case_id --preset bpic17o

# BPIC17 Workflow 子日志：不含案例闭环信息 → 预设显式跳过清洗
python mine_pnml.py EventData/BPIC17/BPIC17W.csv -o result/BPIC17W.pnml \
    --case-id case_id --preset bpic17w

# BPIC17 全量日志（A+O+W 合并）：W 事件拖在 A 终态之后，轨迹边界≠案例边界 → containment
python mine_pnml.py EventData/BPIC17/BPIC2017.xes -o result/BPIC2017.pnml \
    --preset bpic17full

# Sepsis：起始活动不要求首位、终态取 Release A~E + Return ER、变体阈值 0
python mine_pnml.py EventData/Sepsis/Sepsis.xes -o result/Sepsis.pnml \
    --preset sepsis

# Helpdesk：预设自带列名，无需再传 --case-id/--activity/--timestamp
python mine_pnml.py EventData/Helpdesk/helpdesk.csv -o result/helpdesk.pnml \
    --preset helpdesk

# BPIC20 PermitLog：无 lifecycle 列、起始活动不总在首位、终态取 Payment Handled + 各级驳回
python mine_pnml.py EventData/BPIC20/PermitLog.xes -o result/BPIC20permit.pnml \
    --preset bpic20permit

# 不使用预设时等价的手写参数（boundary = 首活动固定、末活动命中终态集合之一）
python mine_pnml.py EventData/BPIC17/BPIC17A.csv -o result/BPIC17A.pnml \
    --case-id case_id --closure-mode boundary \
    --start-activities "A_Create Application" \
    --end-activities "A_Pending,A_Cancelled,A_Denied,A_Complete"
```

---

## 参数约定

### 位置参数

| 参数 | 说明 |
|---|---|
| `input` | 输入事件日志路径（`.xes` 或 `.csv`） |

### 可选参数

| 参数 | 默认值 | 说明 |
|---|---|---|
| `-o` / `--output` | 输入文件名 + `.pnml` | 输出 `.pnml` 路径 |
| `--case-id` | `case:concept:name` | 案例 ID 列名 |
| `--activity` | `concept:name` | 活动列名 |
| `--timestamp` | `time:timestamp` | 时间戳列名 |
| `--lifecycle` | `lifecycle:transition` | 生命周期列名 |
| `--start-lifecycle` | `start` | 闭环起始 lifecycle 值（逗号分隔） |
| `--end-lifecycle` | `complete` | 闭环结束 lifecycle 值（逗号分隔） |
| `--start-activities` | （无） | 闭环起始活动名，逗号分隔；**lifecycle 无判别力时回退使用** |
| `--end-activities` | （无） | 闭环结束活动名，逗号分隔；**lifecycle 无判别力时回退使用** |
| `--start-anywhere` | 关 | 起始活动只需**在案例内出现过**，不要求位于首位（Sepsis 有 55 条轨迹的化验项时间戳早于 `ER Registration`；BPIC20 PermitLog 有 734 条把 `Start trip`/`End trip` 排在 `Permit SUBMITTED` 之前） |
| `--preset` | （无） | 内置日志语义预设（见下节）：`bpic17a` / `bpic17o` / `bpic17w` / `bpic17full` / `bpic20permit` / `helpdesk` / `sepsis`。自动填好**列名**、起止活动集合、`--closure-mode`、`--start-anywhere` 与变体阈值，**显式传入的参数优先于预设** |
| `--closure-mode` | `auto` | 闭环判定方式：`auto` / `lifecycle` / `boundary` / `containment` / `none` |
| `--lifecycle-min-coverage` | `0.01` | lifecycle 具备判别力的最低覆盖率（首事件命中 start 集、末事件命中 end 集的轨迹占比均需 ≥ 此值，否则视为无判别力并回退） |
| `--sample-ratio` | `0.8` | 按案例 ID 的采样比例（训练数据池） |
| `--variant-threshold` | `0.015` | 长尾变体删除阈值（占比低于此值删除，即 **1.5%**；`0` = 保留全部变体）。**变体分布平坦的日志必须调低或置 0**，否则会清空训练池（见 `sepsis` 预设） |
| `--noise-threshold` | `0.1` | Inductive Miner 降噪参数（**建议 0.1~0.2**） |
| `--seed` | `42` | 随机种子（固定后结果可复现） |

### 关键判定逻辑约定

1. **闭环判定**（需求 2 的「两者都要」）由 `--closure-mode` 决定：

   | 模式 | 判定规则 |
   |---|---|
   | `auto`（默认） | 先检验 lifecycle 是否有**判别力**（首事件命中 `--start-lifecycle`、末事件命中 `--end-lifecycle` 的轨迹占比均 ≥ `--lifecycle-min-coverage`）：有 → 用 lifecycle 判定；无 → 回退活动名边界判定；两者都不可用 → **报错退出**（不再静默保留全部轨迹） |
   | `lifecycle` | 首事件 lifecycle ∈ start 集 **且** 末事件 lifecycle ∈ end 集 |
   | `boundary` | 首活动 ∈ 起始活动集 **且** 末活动 ∈ 结束活动集 |
   | `containment` | 首活动 ∈ 起始活动集 **且** 案例内出现过结束活动（不要求位于末位） |
   | `none` | 不清洗，原样保留（必须显式声明，会告警） |

   lifecycle 取值比较前统一 `strip().lower()`（BPIC17 用 `ate_abort`，部分日志用 `ATE_ABORT`）。

   > **为什么需要判别力门槛与 `containment`**：`lifecycle:transition` 并非在所有日志里都能表达案例生命周期。
   > 以 BPIC17 为例（实测 1,202,267 个事件 / 31,509 条轨迹）：
   >
   > - `A_*`（Application，239,595 事件）与 `O_*`（Offer，193,849 事件）子日志的 `lifecycle:transition` **恒为 `complete`**，不含 `start`，完全没有判别力；这两域的"状态"实际编码在**活动名**里（`A_Submitted` / `A_Accepted` / `A_Complete` …）。
   > - `W_*`（Workflow，768,823 事件）子日志的 lifecycle 是**任务级**生命周期（`suspend` 28.0% / `schedule` 19.4% / `start` 16.7% / `resume` 16.5% / `ate_abort` 11.1% / `complete` 5.4% / `withdraw` 2.8%）：**首事件永远是 `schedule`，`start` 出现在首事件的比例为 0**，末事件只有 18.6% 是 `complete`。
   > - 全量日志中 W 事件常常拖在 A 终态之后，**轨迹边界 ≠ 案例边界**：27,071 / 31,509（86%）的轨迹末事件是 `W_*` 的 `ate_abort` / `suspend` / `withdraw`，而 31,509 / 31,509 的案例都含 A 终态。
   >
   > 结论：BPIC17 **不能**按 `lifecycle:transition` 拆分生命周期。已拆好的 A/O 子日志用 `boundary` + 活动名终态集合；全量日志（W 事件拖在 A 终态之后）用 `containment`。

2. **轨迹变体** = 按 `[案例 ID, 时间戳]` 排序的活动名序列（与 `pm4py.get_variants` 定义一致）。

   > ⚠️ 定位「案例 → 变体」时**排序键必须带上案例 ID**。若只按 `timestamp` 全局排序，同一时刻的事件会跨案例
   > 交错、且 pandas 默认 quicksort 不稳定，得到的变体序列会与 pm4py 不一致，进而把这些轨迹当成"长尾"误删。
   > 实测在 Sepsis（1,050 条轨迹）上有 675 条轨迹受影响。现已在 `filter_long_tail_variants` 中加入一致性校验，
   > 不一致时直接报错而不是静默误删。

3. **清洗产出保护**（每一步都不允许"静默产出退化模型"）：
   - 闭环清洗后轨迹数为 0 → **报错退出**；保留率 < 1% → `[warn]`；
   - 长尾变体清洗后轨迹数为 0 → **报错退出**（并回显本日志最高频变体占比）；保留率 < 5% → `[warn]`。

4. **降噪参数** `--noise-threshold`：IMf 自动剪除残留低概率偏差依赖边；IMf 由构造保证输出的 Petri 网健全（soundness），初始标识置于 `source`、结束标识置于 `sink`。注意 IMf 对**空日志**不会报错，会返回一个 2 库所 1 变迁的退化网，因此上手保护必须做在上游。

---

## 内置预设

### BPIC17

BPIC17 的案例闭环是**「起始活动唯一 + 终态多路」**：`case_id` 决定案例归属，而"这个案例是否走完"只能看
**末事件的活动名**落在哪个终态上，`lifecycle:transition` 无法表达。实测各活动「总出现次数 / 作为轨迹末事件的案例数」：

**Application（`BPIC17A`，31,509 条轨迹）**

| 活动 | 总出现 | 作为末事件 | 性质 |
|---|---|---|---|
| `A_Create Application` | 31,509 | 0 | **唯一首活动**（31,509/31,509 的轨迹以它开头） |
| `A_Pending`（延迟） | 17,228 | 17,228 | 纯终态（从不出现在中间） |
| `A_Cancelled`（取消） | 10,431 | 10,431 | 纯终态（从不出现在中间） |
| `A_Denied`（拒绝） | 3,753 | 3,752 | 纯终态 |
| `A_Complete`（完成） | 31,362 | 53 | 绝大多数是中间态；53 条以它收尾（仍算闭环） |
| `A_Incomplete` | 23,055 | 42 | 中间态；42 条以它收尾 → **未走出决定，判为未闭环** |
| `A_Validating` | 38,816 | 3 | 中间态；3 条以它收尾 → **未闭环** |
| `A_Accepted` / `A_Concept` / `A_Submitted` | 31,509 / 31,509 / 20,423 | 0 | 中间态 |

**Offer（`BPIC17O`，31,509 条轨迹）**

| 活动 | 总出现 | 作为末事件 | 性质 |
|---|---|---|---|
| `O_Create Offer` | 42,995 | 0 | **唯一首活动** |
| `O_Cancelled` | 20,898 | 14,901 | 纯终态 |
| `O_Accepted` | 17,228 | 12,792 | 纯终态 |
| `O_Refused` | 4,695 | 3,720 | 纯终态 |
| `O_Returned` | 23,305 | 33 | 多数是中间态；33 条以它收尾（算闭环） |
| `O_Sent (mail and online)` / `O_Sent (online only)` | 39,707 / 2,026 | 51 / 12 | 已发出未答复 → **未闭环** |

**预设定义**（`mine_pnml.py` 中的 `PRESETS`）

| 预设 | `--closure-mode` | 起始活动 | 结束活动 | 清洗结果（实测） |
|---|---|---|---|---|
| `bpic17a` | `boundary` | `A_Create Application` | `A_Pending` / `A_Cancelled` / `A_Denied` / `A_Complete` | 保留 **31,464 / 31,509**（剔除 42 条 `A_Incomplete` + 3 条 `A_Validating` 收尾的残缺轨迹） |
| `bpic17o` | `boundary` | `O_Create Offer` | `O_Accepted` / `O_Cancelled` / `O_Refused` / `O_Returned` | 保留 **31,446 / 31,509**（剔除 63 条 `O_Sent*` 收尾的未答复轨迹） |
| `bpic17w` | `none` | — | — | 不做清洗（W 域是任务级生命周期，单看 W 子日志不含案例闭环信息） |
| `bpic17full` | `containment` | `A_Create Application` | `A_Pending` / `A_Cancelled` / `A_Denied` / `A_Complete` | 保留 **31,509 / 31,509**（所有案例都含 A 终态） |

> A/O 子日志用 `boundary`（**末**事件命中终态集）。若改用 `containment`，由于几乎所有案例中途都会经过
> `A_Complete` / `O_Returned`，会退化成"全保留"，起不到清洗作用。
>
> **全量日志（`BPIC2017.xes`）必须用 `containment`**：W 事件常常拖在 A 终态之后，
> 轨迹边界 ≠ 案例边界 —— 首事件唯一是 `A_Create Application`（31,509/31,509），但末事件被
> `W_Validate application`（12,662）/ `W_Call after offers`（9,457）/ `O_Cancelled`（4,436）等主导，
> 若用 `boundary` 只保留 ~2 条。`containment` 的语义是「申请子流程已走到决定」（案例内含 A 终态），
> 而 31,509/31,509 的案例都含 A 终态，故全量日志的清洗本质是「校验申请闭环成立」而非剔除残缺轨迹。
>
> 未传 `--preset` 也未传起止活动名时，程序会报错退出；若日志与某个预设吻合，错误信息会直接给出
> `★ 本日志与内置预设 'bpic17a' 吻合，直接加 --preset bpic17a 即可。` 的提示。

### Sepsis（Mannhardt）

1,050 条轨迹 / 15,214 事件 / 16 个活动。它与 BPIC17 有两点关键差异：

1. **`lifecycle:transition` 同样恒为 `complete`**（15,214/15,214），无判别力；
2. **首活动不唯一**：`ER Registration` 出现在 **1,050/1,050** 个案例中，但只有 **995** 条以它开头 ——
   55 条轨迹有化验项（`Leucocytes` / `CRP` / `IV Liquid` …）的时间戳早于登记。故起始用
   「案例内出现」而非「必须首位」（`--start-anywhere`）。

终态分布（14 种，**没有唯一的闭环标记**）：

| 末事件 | 案例数 | 性质 |
|---|---|---|
| `Release A` | 393 | 出院去向，真终态 |
| `Return ER` | 291 | 返回急诊（294 次出现中 291 次在末位），真终态 |
| `IV Antibiotics` | 87 | **治疗中途记录截止** |
| `Release B` | 55 | 出院去向，真终态 |
| `ER Sepsis Triage` | 49 | **治疗中途记录截止** |
| `Leucocytes` / `CRP` / `LacticAcid` / `IV Liquid` | 44 / 41 / 24 / 12 | **仅剩化验项**，记录截止 |
| `Release C` | 19 | 出院去向，真终态 |
| `Admission NC` / `Admission IC` | 14 / 0 | 转入病房，记录截止 |
| `Release D` / `Release E` | 14 / 5 | 出院去向，真终态 |
| `ER Triage` | 2 | 记录截止 |

候选语义与保留案例数（实测）：

| 语义 | 终态集合 | start 在首位 | start 在案例内 |
|---|---|---|---|
| 不过滤 | 全部 14 种 | 995 | **1,050** |
| 严格：仅 `Release A~E` | 5 种 | 459 | 486 |
| **预设采用**：`Release A~E` + `Return ER` | 6 种 | 734 | **777** |
| 宽松：再加 `Admission NC`/`IC` | 8 种 | 748 | 791 |
| 极松：末位出现 ≥5 次的活动 | 13 种 | 993 | 1,048 |

> **为什么 `sepsis` 预设把变体阈值设为 0**：Sepsis 的变体分布**极其平坦**——
> 全量 846 个变体 / 1,050 条轨迹（最大变体 3.33%）；闭环后的 777 条里 **728 个变体**，
> 最大变体只有 5 条（**0.64%**）。因此**任何 ≥0.7% 的阈值都会把训练池清空**。
> 预设关闭该步骤；若确实要降噪，可显式传 `--variant-threshold 0.002`（保留 34 个变体 / 83 条轨迹）。

### Helpdesk（`EventData/Helpdesk/helpdesk.csv`）

只有 `CaseID, ActivityID, CompleteTimestamp` 三列：**没有 `lifecycle:transition` 列**，
且 `CaseID`、`ActivityID` 都是整数（pm4py 要求案例 ID / 活动列为字符串，`load_log` 会自动转成标签列）。

结构与 BPIC17 **恰好相反**——「终态唯一、起始多路」：

| 位置 | 取值 | 案例数 |
|---|---|---|
| **末事件** | `ActivityID = 6` | **3,804 / 3,804（100%，唯一终态）** |
| 首事件 | `1` | 3,644 |
| | `3` | 108 |
| | `8` | 48 |
| | `6` / `2` / `9` | 2 / 1 / 1 |

`ActivityID = 1` 出现在 **3,749 / 3,804** 个案例中；剩下 **55 条完全不含 1**
（如 `['8','9','6']`、`['8','6']`、`['3','8','6']`），记录是从"已处理/已解决"阶段才开始、
缺了受理环节 → 判为残缺轨迹剔除。故起始同样用 `--start-anywhere`。

变体分布有明确头部（154 个变体，最大变体 2,173 条 = **57.1%**），**默认阈值 1.5% 合理**，
故预设不覆盖 `--variant-threshold`。

### BPIC20 PermitLog（`EventData/BPIC20/PermitLog.xes`）

7,065 条轨迹 / 86,581 事件 / 50 个活动，**没有 `lifecycle:transition` 列**。

起始活动同样不总在首位：`Permit SUBMITTED by EMPLOYEE` 出现在 **7,050 / 7,065** 个案例中，
但只有 **6,319** 条以它开头 —— 734 条把 `Start trip` / `End trip` 排在它前面
（差旅事件的业务时间早于行政审批的时间戳），12 条以 `Permit SAVED by EMPLOYEE` 开头（从未提交）→ `--start-anywhere`。

末事件 12 种，按「是否有结局」分成两类：

| 末事件 | 案例数 | 性质 |
|---|---|---|
| `Payment Handled` | 5,474 | **成功结案**（报销已支付） |
| `Permit REJECTED by MISSING` | 38 | **驳回结案** |
| `Permit REJECTED by EMPLOYEE` | 31 | **驳回结案** |
| `Declaration REJECTED by EMPLOYEE` | 28 | **驳回结案** |
| `Declaration REJECTED by MISSING` / `by SUPERVISOR` | 2 / 1 | **驳回结案** |
| `Send Reminder` | 991 | 停在"催员工提交声明"→ **未闭环** |
| `End trip` | 453 | 旅行结束但声明未提交 → **未闭环** |
| `Declaration SAVED by EMPLOYEE` | 28 | 已保存未提交 → **未闭环** |
| `Permit FINAL_APPROVED by SUPERVISOR` | 14 | 许可通过后无后续 → **未闭环** |
| `Permit SAVED by EMPLOYEE` | 4 | 已保存未提交 → **未闭环** |
| `Request Payment` | 1 | 出现在 `Payment Handled` **之后**，记录异常 → **未闭环** |

候选语义与保留案例数（实测，`start_anywhere`）：

| 终态集合 | 终态数 | 保留 |
|---|---|---|
| 仅 `Payment Handled` | 1 | 5,474 |
| **预设采用**：`Payment Handled` + 全部 `Permit REJECTED*` + `Declaration REJECTED*` | 15 | **5,574** |
| 再加 `End trip` | 16 | 5,916 |
| 全部 12 种末活动 | 12 | 7,050（等于不过滤） |

> 预设把**全部 14 种** `*REJECTED*` 活动都列入终态集（而非只列实际出现在末位的 5 种）：语义上"任一级审批驳回"都是结案，
> 与只列 5 种在 `boundary` 下结果相同（同为 5,574），但语义更完整。
>
> 变体分布：1,478 个变体 / 7,065 轨迹（最大变体 956 条 = 13.53%），默认 1.5% 阈值可用（保留 11 个变体 / 3,192 条），
> 故预设不覆盖 `--variant-threshold`。

| 预设 | `--closure-mode` | 起始活动 | 结束活动 | 变体阈值 | 清洗结果（实测） |
|---|---|---|---|---|---|
| `bpic17a` | `boundary` | `A_Create Application` | `A_Pending`/`A_Cancelled`/`A_Denied`/`A_Complete` | 1.5% | 31,464 / 31,509 |
| `bpic17o` | `boundary` | `O_Create Offer` | `O_Accepted`/`O_Cancelled`/`O_Refused`/`O_Returned` | 1.5% | 31,446 / 31,509 |
| `bpic17w` | `none` | — | — | 1.5% | 31,509 / 31,509（不清洗） |
| `bpic17full` | `containment` | `A_Create Application` | `A_Pending`/`A_Cancelled`/`A_Denied`/`A_Complete` | **0** | 31,509 / 31,509 |
| `bpic20permit` | `boundary` + `start-anywhere` | `Permit SUBMITTED by EMPLOYEE` | `Payment Handled` + 全部 `Permit/Declaration REJECTED*` | 1.5% | **5,574 / 7,065** |
| `helpdesk` | `boundary` + `start-anywhere` | `1` | `6` | 1.5% | **3,749 / 3,804** |
| `sepsis` | `boundary` + `start-anywhere` | `ER Registration` | `Release A`~`E` + `Return ER` | **0** | **777 / 1,050** |

> 每个预设都能用 `--preset <名>` 单独跑通自己的数据集（列名也由预设的候选列表自动匹配，`.csv` / `.xes` 通用）。
> 预设定义见 `mine_pnml.py` 的 `PRESETS`。

> 该 CSV 只有数字 `ActivityID`，**没有活动名称映射**，因此预设直接以 `"1"` / `"6"` 作为起止活动标签。

---

## 验证

```bash
python _test_mine_pnml.py   # 生成合成日志（.csv + .xes）→ 跑通全流程 → 校验 .pnml 含标记
```

已验证的预设端到端结果：

| 预设 | 输入 | [2] 闭环后 | [4] 变体清洗后 | [5] IMf |
|---|---|---|---|---|
| `bpic17a` | `BPIC17A.csv` | 31,464 / 31,509 | 22,271 | 11 库所 / 15 变迁 / 30 弧 |
| `bpic17o` | `BPIC17O.csv` | 31,446 / 31,509 | 20,650 | 11 库所 / 17 变迁 / 34 弧 |
| `bpic17full` | `BPIC2017.xes` | 31,509 / 31,509 | 25,207（阈值 0） | 49 库所 / 65 变迁 / 144 弧 |
| `bpic20permit` | `PermitLog.xes` | 5,574 / 7,065 | 2,055 | 18 库所 / 25 变迁 / 50 弧 |
| `helpdesk` | `helpdesk.csv` | 3,749 / 3,804 | 2,561 | 10 库所 / 14 变迁 / 28 弧 |
| `sepsis` | `Sepsis.xes` | 777 / 1,050 | 622 | 26 库所 / 32 变迁 / 76 弧 |
