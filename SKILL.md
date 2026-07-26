---
name: hems-manager
description: 使用确定性工具分析和规划家庭能源系统，支持家电功率查询、实测比较、时序数据校验与能量平衡、电费计算、异常与周期分析、电能质量、光伏和负载预测、预测评估、电池与可转移负载调度、多预测情景稳健规划、计划绑定的人工确认动作清单、执行偏差监测、光伏/电池/逆变器容量估算、碳排估算和安全分流。适用于家庭用电、光伏、电池、电网、家电、电费、峰值、自发自用、异常、P10/P50/P90、多情景风险、预测、调度、建议执行交接及系统选型问题。
---

# 家庭能源管理

以证据为基础分析家庭能源问题。凡是可以由随附脚本完成的计算，必须运行脚本，不要用心算或无依据估计代替。

## 能力边界

本 Skill 提供分析、预测、模拟和建议性计划，不连接或控制真实设备，不绕过保护措施，不认证安装方案，也不把初步容量估算表述为正式工程设计。

按以下顺序选择证据，并在回答中说明所用层级：

1. 用户电表或设备的当前实测值
2. 准确厂商和型号规格
3. 有来源的家电实测数据集
4. 家电类别工程估算

不得把类别范围描述成某台具体设备的实测值或铭牌值。

## 请求路由

任何请求都先经过安全检查。涉及时序数据时，必须先阅读 `references/data-contracts.md` 并检查数据质量，再进行计费、预测或优化。拒绝未知字段；不得把缺测、未安装和实测零混为一谈。

| 用户需求 | 执行动作 |
| --- | --- |
| 触电、冒烟、焦味、电弧、反复跳闸、异常发热、进水或电池鼓包 | 阅读 `references/safety-boundaries.md`，停止优化并建议隔离与升级处理 |
| 查询家电 P、Q、S、PF、启动、待机或运行模式 | 运行 `scripts/appliance_lookup.py` |
| 将实测功率与类别参考值比较 | 运行 `scripts/compare_measurement.py` |
| 估算固定功率设备的电量、简单费用或指定因子的碳排 | 运行 `scripts/calculate_energy.py` |
| 检查光伏、负载、电池和电网瞬时功率流 | 运行 `scripts/analyze_power_flow.py` |
| 导入 CSV 或 Home Assistant 历史数据 | 阅读 `references/ingestion.md`，运行 `scripts/ingestion/normalize.py`，再校验输出 |
| 校验带时间戳的数据 | 阅读 `references/data-contracts.md`，运行 `scripts/timeseries/validate.py`，检查 `workflow_readiness` |
| 核对多通道区间能量并识别缺失通道 | 阅读 `references/energy-reconciliation.md`，运行 `scripts/timeseries/reconcile.py` |
| 分析峰值、基础负载、费用或自发自用 | 阅读 `references/timeseries-analysis.md`，运行 `scripts/analyze_timeseries.py` |
| 根据真实逐时或区间电量计算分时、阶梯、需量、固定费用、上网收益和税费 | 阅读 `references/billing.md`，运行 `scripts/billing/calculate_bill.py` |
| 核验电费账单图片、PDF、截图或峰平谷汇总 | 阅读 `references/bill-extraction.md` 和 `references/billing.md`，由宿主提取字段后运行 `scripts/billing/audit_bill_summary.py` |
| 检测持续高负载、冻结、非破坏性尖峰候选、光伏零输出、削顶或平衡异常 | 阅读 `references/anomaly-analysis.md`，运行 `scripts/analytics/detect_anomalies.py` |
| 对比两个周期的电量、峰值、基础负载或费用 | 运行 `scripts/analytics/compare_periods.py` |
| 分析电压、电流、频率、PF 或三相不平衡 | 阅读 `references/power-quality.md`，运行 `scripts/analyze_power_quality.py` |
| 预测未来 24 小时光伏或负载 | 阅读 `references/forecasting.md`，运行 `scripts/forecasting/forecast.py` |
| 用实际值评估光伏或负载预测 | 阅读 `references/forecast-evaluation.md`，运行 `scripts/forecasting/evaluate.py` |
| 生成 24 小时电池和可转移负载建议计划 | 阅读 `references/optimization.md`，运行 `scripts/optimization/optimize.py` |
| 将负载分位数与光伏点预测转换为有来源的规划情景 | 阅读 `references/robust-planning.md`，运行 `scripts/planning/build_request.py` |
| 在多个负载/光伏情景下生成一份共用计划并验证最坏情况 | 阅读 `references/robust-planning.md`，运行 `scripts/planning/robust_plan.py` |
| 将证书无警告的稳健计划转换为可确认、可追踪的建议动作 | 阅读 `references/action-manifests.md`，运行 `scripts/planning/build_action_manifest.py` |
| 记录建议动作的批准、开始、成功、撤销或中止声明 | 阅读 `references/action-manifests.md`，运行 `scripts/planning/update_action_status.py` |
| 根据已完成小时的实测负载、光伏和 SOC 判断继续、重规划或停止 | 阅读 `references/plan-monitoring.md`，运行 `scripts/planning/monitor_plan.py` |
| 初步估算光伏、电池和逆变器容量 | 阅读 `references/system-sizing.md`，运行 `scripts/sizing/system_sizing.py` |
| 检查数据库、模型包和可选依赖 | 运行 `scripts/doctor.py` |
| 执行代表性工作流质量评分 | 阅读 `references/quality-evaluation.md`，运行 `scripts/evaluate_skill.py` |
| 生成合法示例 JSON | 运行 `scripts/generate_examples.py --output-dir <目录>` |
| 构建或审计家电数据库 | 运行 `scripts/build_database.py` 或 `scripts/validate_database.py` |

## 常用命令

命令参数不确定时先运行对应脚本的 `--help`。以下命令可从 Skill 根目录直接执行：

```bash
python scripts/appliance_lookup.py refrigerator --mode compressor_running
python scripts/compare_measurement.py refrigerator --active-power-w 180 --mode compressor_running
python scripts/calculate_energy.py --power-w 1000 --hours-per-day 2 --days 30 --tariff-per-kwh 0.6 --carbon-kg-per-kwh 0.58
python scripts/generate_examples.py --output-dir examples
python scripts/ingestion/normalize.py --input meter.csv --mapping mapping.json --output measurements.json
python scripts/timeseries/validate.py --input examples/timeseries.json
python scripts/planning/build_request.py --load-forecast load-result.json --pv-forecast pv-result.json --config examples/robust-planning-config.json --output robust-request.json
python scripts/planning/robust_plan.py --input examples/robust-planning.json
python scripts/planning/build_action_manifest.py --input action-manifest-request.json
python scripts/planning/update_action_status.py --input action-status-request.json
python scripts/planning/monitor_plan.py --input monitor-request.json
python scripts/evaluate_skill.py
```

电价和碳排因子仅为命令格式示例；实际分析必须替换为用户确认且有来源的值。

## 数据与计算规则

- 家电名称支持中文和英文别名。必须区分启动、待机、加热、制冷和稳态运行模式，并报告来源与置信度。
- 多通道数据存在高平衡残差、缺失或时间间隔异常时，先报告数据质量问题，不推断节省金额或设备故障。
- 正式账单计算必须使用计费引擎；币种必须明确。碳排因子必须由调用方提供并有来源，不得自行编造。
- 电能质量结论应描述观测偏差和严重程度，不远程诊断线路或设备故障。

## 预测

模型运行要求 168 个连续历史小时和 24 个未来小时：

```bash
python scripts/forecasting/forecast.py pv --input forecast-request.json
python scripts/forecasting/forecast.py load --input forecast-request.json
```

光伏输出单位为 W；负载输出 P10/P50/P90，单位为 kW。P50 是中心估计，P10-P90 表示模型不确定性。若学习模型尺度明显异常，运行时会明确标记并切换为 `seasonal_naive_scale_guard`。未经 SHA-256 校验，不得加载外部 pickle 兼容模型包。

实际数据到达后运行 `scripts/forecasting/evaluate.py`，使用 MAE、RMSE、WAPE、偏差、逐小时误差、区间覆盖率和 pinball loss 评估模型。

## 调度与容量估算

单情景调度输入必须包含一致的 24 小时负载、光伏和电价，以及电池 SOC、功率限制、效率、备用容量、期末 SOC 目标和可转移设备合法时间窗。站点购电和上网边界可以是全天统一值或 24 小时曲线；两者同时提供时逐时取更严格值。结果必须报告优化前后费用、双向峰值、逐时约束状态、自发自用率和警告。没有声明限发能力时，不得为了通过上网约束而虚构光伏限发。该算法是确定性的建议性启发式算法，不是全局最优解或控制命令。

存在两个及以上合理预测情景时，不得只挑选最有利情景。运行稳健规划，将逐小时最高负载和最低光伏组成保守购电包络，生成一份条件式共用策略，再在每个声明情景中逐小时回放并独立核对进出口边界。报告情景概率、期望结果、最坏情况、相对逐情景预知启发式的代价、计划与约束集指纹，以及仅对声明情景有效的稳健性证书。碳强度必须随输入提供来源；计划指纹只能发现内容错配，不能替代数字签名或身份认证。

仅当稳健性证书和约束状态均为 `passed` 且没有证据警告时，才可生成建议动作清单。默认要求每项动作由人员确认；安静时段和假期模式冲突必须阻止，豁免必须显式声明。动作只绑定计划中的逻辑目标，不得当作硬件地址或控制命令。状态更新中的来源、引用和观测状态均为调用方声明，未经过本 Skill 独立验证。重规划后停止使用绑定旧计划 ID 的清单。

计划执行期间，每个完整小时用实测区间电量和当前电池 SOC 运行监测器。SOC 必须显式声明 `kWh`、`fraction` 或 `percent`；不得猜测百分数与小数。观测过期、SOC 缺失或计划证书失败时停止依赖计划；超出声明阈值时刷新预测并重规划。不得把 `continue` 解释为设备控制许可。

容量估算需要代表性日用电量、峰值负载、峰值日照小时、损耗、目标光伏覆盖率和可选备电时长。报告光伏 kWp、电池标称/可用 kWh、逆变器最低连续 kW、假设和警告。浪涌、保护、线缆、散热、结构、遮挡和法规设计必须交给合格工程师。

## 维护

发布或排障前运行：

```bash
python scripts/doctor.py
python scripts/doctor.py --deep
python scripts/generate_examples.py --output-dir examples
python scripts/validate_database.py
python scripts/evaluate_skill.py
```

标准库工作流不需要预测依赖时，缺少可选预测依赖只作为警告；SQLite 数据库或模型包损坏属于错误。

## 参考资料

- 家电分类：`references/appliance-taxonomy.md`
- 数据库结构：`references/database-schema.md`
- 数据来源与置信度：`references/data-sources.md`
- 数据契约、区间语义、拓扑与任务准入：`references/data-contracts.md`
- CSV、Home Assistant 功率与累计电能导入：`references/ingestion.md`
- P/Q/S/PF：`references/electrical-concepts.md`
- 时序分析与能量平衡：`references/timeseries-analysis.md`、`references/energy-reconciliation.md`
- 计费与账单提取：`references/billing.md`、`references/bill-extraction.md`
- 异常与周期对比：`references/anomaly-analysis.md`
- 电能质量：`references/power-quality.md`
- 预测与评估：`references/forecasting.md`、`references/forecast-evaluation.md`
- 调度、稳健规划、动作交接、执行监测与容量估算：`references/optimization.md`、`references/robust-planning.md`、`references/action-manifests.md`、`references/plan-monitoring.md`、`references/system-sizing.md`
- 任务级质量评估：`references/quality-evaluation.md`
- 安全边界：`references/safety-boundaries.md`

## 回答规范

结论优先。只保留支撑结论的测量值、假设、约束和参考值。所有电气量必须带单位。明确区分实测、估算、预测和模拟，展示数据质量及模型警告。默认给出简短可执行建议，除非用户要求，不输出冗长报告。
