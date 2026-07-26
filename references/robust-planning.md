# 多情景稳健规划

当负载或光伏预测存在两个及以上合理情景时，使用本流程生成一份所有声明情景共用的 24 小时建议策略。该工具不控制设备，也不声称求得数学全局最优解。

```bash
python scripts/generate_examples.py --output-dir examples
python scripts/planning/robust_plan.py \
  --input examples/robust-planning.json \
  --output robust-result.json
```

## 从预测结果构建情景

负载模型输出 P10/P50/P90，单位为 kW；光伏模型输出点预测，单位为 W。不要手工复制或换算。先准备 `hems-robust-planning-config-v1` 配置，再运行：

```bash
python scripts/generate_examples.py --output-dir examples
python scripts/planning/build_request.py \
  --load-forecast load-result.json \
  --pv-forecast pv-result.json \
  --config examples/robust-planning-config.json \
  --output robust-request.json
python scripts/planning/robust_plan.py \
  --input robust-request.json \
  --output robust-result.json
```

构建器执行以下校验：

- 两份结果必须是状态为 `ok` 的 `hems-forecast-v1`，模型类型和单位必须分别为负载 kW 分位数与光伏 W。
- 24 个时间戳必须带偏移、逐小时连续、彼此一致，并与规划开始时间相同。
- 负载必须满足 P10 ≤ P50 ≤ P90，模型包摘要必须是 64 位十六进制 SHA-256。
- 负载 kW 按一小时间隔转换为 kWh；光伏 W 除以 1000 转换为每小时 kWh。
- `pv_relative_uncertainty` 必须在 0 到 1 之间。乐观、中心和压力情景分别使用 `PV × (1+u)`、`PV` 和 `PV × (1-u)`。
- 上游模型方法、模型包摘要、序列 ID 和警告写入每个情景的 `provenance`。

`pv_relative_uncertainty` 和三种 `scenario_probabilities` 是调用方声明的假设，不是模型自动学得的概率。应根据历史光伏预测误差或有来源的天气情景设置，并在回答中明确说明。

## 输入契约

输入版本为 `hems-robust-planning-v1`，未知字段会被拒绝。

- `planning_context`：必须提供带 UTC 偏移的整点 `start`、IANA `timezone`、三字母大写 `currency` 和固定为 60 的 `interval_minutes`。时间戳偏移必须与时区匹配。
- `scenarios`：至少两个情景；每个情景包含唯一 `id`、正数 `probability`、24 个非负 `load_kwh`、24 个非负 `pv_kwh`，以及含非空 `source` 和 `method` 的 `provenance`。可选 `provenance.warnings` 保留上游模型警告。所有概率之和必须为 1。
- `import_price_per_kwh`：24 个非负购电价格；`export_price_per_kwh` 可省略，默认全零。
- `battery`、`shiftable_loads`、`constraints`：与 `hems-optimization-v1` 一致。每个情景的原始负载都必须包含可转移设备在原始时间窗内的负载。
- `carbon`：可选。提供时必须同时包含 24 个非负 `grid_intensity_kg_per_kwh` 和非空 `source`。工具只计算购电对应的运行碳排，不给上网电量虚构碳抵扣。

输入情景必须来自可解释的预测区间、天气情景、历史误差分位数或用户明确假设。不要为了让证书通过而删除不利情景。

## 方法

工具逐小时取所有情景的最高负载和最低光伏，形成 `pointwise_upper_load_lower_pv_envelope`。单情景调度器在该保守包络上生成共用策略，然后将以下条件式动作回放到每个情景：

- 可转移负载使用同一建议启动时间。
- 禁止电网充电时，电池充电量不超过当时实际光伏富余。
- 电池放电量不超过当时实际本地缺口、计划上限和 SOC 可用量。
- 所有动作继续受电池上下限、效率、期末 SOC 和逐时电网进出口边界约束。
- 情景回放发现购电超限时，只能在剩余放电能力和 SOC 下限内增加放电；发现上网超限时，只能在剩余充电能力和 SOC 上限内增加吸收。

最高负载/最低光伏包络提供逐小时净购电上界，适合构建保守购电策略，但不是上网功率上界。上网边界因此必须在每个原始情景中逐小时回放并单独证明；电池无法吸收且未配置光伏限发时，证书必须失败。包络把不同情景的逐时极值组合在一起，可能形成任何原始情景都不会出现的保守组合；其可行性是构造诊断，不属于 `declared_scenarios_only` 证书的通过条件。情景集合之外的天气、行为、停电或设备故障不在证书范围内。

## 输出解释

结果版本为 `hems-robust-planning-result-v1`。

- `envelope.decision_trace`：每小时由哪些情景贡献最高负载和最低光伏。
- `battery_context`：有电池时保留计划采用的容量及 SOC 上下界，供后续实时 SOC 单位换算交叉检查；无电池时为 `null`。
- `shared_policy`：唯一共用的负载转移与电池策略。
- `scenario_results`：每个情景的来源证据、优化前后费用、购售电、进出口边界状态、峰值、自发自用、碳排、期末 SOC 和逐小时回放。
- `portfolio_summary`：概率加权的期望费用和碳排、最坏费用情景、最坏进出口峰值及最大边界超限。
- `cost_delta_vs_perfect_foresight_heuristic`：共用策略相对“提前知道该情景后再运行同一启发式”的费用差；该参考不是数学全局最优值。
- `robustness_certificate`：只证明声明情景中的逐时进出口边界和期末 SOC 是否全部满足。进出口和综合状态分开报告；上游预测存在警告时，证书 `status` 为 `passed_with_evidence_warnings`，而不是无条件的 `passed`。`scope` 固定为 `declared_scenarios_only`。
- `plan_identity`：包含输入指纹、约束集 ID 和覆盖完整计划内容的计划 ID。它用于发现意外修改或错配，不是带密钥的数字签名，不能证明提交者身份。

约束判断始终使用未舍入的内部功率；仅在 JSON 输出时保留 6 位小数。后续监测器按该序列化精度设置容差，避免显示值等于上限却被误判为超限。

证书失败时不得隐藏失败情景。先检查进出口边界是否物理可行、电池备用容量是否过高、可转移负载时间窗是否过窄，以及情景是否包含不一致的设备基线。

只有证书状态为 `passed` 且没有证据警告时，才可按照 `references/action-manifests.md` 生成绑定计划 ID 的人工确认动作清单。`passed_with_evidence_warnings` 必须先刷新证据并重建计划。

计划到约束集的显式绑定参考了 [S2 JSON PEBC.Instruction](https://github.com/flexiblepower/s2-json/blob/main/messages/PEBC.Instruction.schema.json) 的 `power_constraints_id`；共享设备/站点容量参考了 [FlexMeasures group constraints](https://github.com/FlexMeasures/flexmeasures/blob/main/documentation/tut/toy-example-group-constraints.rst)；本实现采用本仓库自己的确定性 JSON 指纹和情景回放。
