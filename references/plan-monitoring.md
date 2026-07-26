# 计划执行监测

日内预测会偏离实际值。生成 `hems-robust-planning-result-v1` 后，每个小时结束时使用 `scripts/planning/monitor_plan.py` 比较已完成区间的负载、光伏和电池 SOC，决定：

- `continue`：观测仍在调用方声明阈值内，继续监测建议计划。
- `replan`：负载、光伏或 SOC 已明显偏离，刷新预测并重新生成计划。
- `stop`：观测过期、计划约束证书失败或电池计划缺少当前 SOC，不应继续依赖该计划。

这只是建议性判断，不发送设备命令。本地 BMS、逆变器和电气保护始终拥有安全控制权。

```bash
python scripts/planning/monitor_plan.py \
  --input monitor-request.json \
  --output monitor-result.json
```

## 输入契约

输入版本为 `hems-plan-monitor-v1`，未知字段会被拒绝。

```json
{
  "schema_version": "hems-plan-monitor-v1",
  "plan": {},
  "evaluation_time": "2026-01-01T01:05:00+08:00",
  "observation": {
    "interval_start": "2026-01-01T00:00:00+08:00",
    "recorded_at": "2026-01-01T01:00:00+08:00",
    "load_kwh": 1.05,
    "pv_kwh": 0.0,
    "battery_soc": {
      "value": 40,
      "unit": "percent",
      "capacity_kwh": 5
    }
  },
  "thresholds": {
    "max_observation_age_minutes": 15,
    "energy_tolerance_kwh": 0.05,
    "load_excess_fraction": 0.2,
    "pv_shortfall_fraction": 0.2,
    "soc_deviation_kwh": 0.25
  }
}
```

`plan` 必须是状态为 `ok`、模式为 `advisory_only` 的稳健规划结果。监测器会重新计算计划 ID 和约束集 ID，并用每个情景的 24 个逐时负载、光伏、充放电和购售电重算功率平衡、进出口互斥、逐时边界、汇总峰值及期末 SOC；共用策略也执行同样的一致性检查。不一致时返回 `stop` 和 `plan_evidence_inconsistent`，不盲信证书、购售电字段或汇总峰值。由于计划 JSON 输出保留 6 位小数，独立重算使用与该序列化精度相匹配的微小容差。

证书范围固定为 `declared_scenarios_only`：声明情景全部满足时，保守负载上界/光伏下界组合本身可以是不可行的构造诊断，不会被监测器额外改写为证书失败；但其共用策略字段若自相矛盾，仍会作为完整性问题停止。

`interval_start` 必须精确匹配计划的某个小时；`recorded_at` 不得早于该小时结束时间；`evaluation_time` 不得早于观测时间。新鲜度按“区间结束到评估时间”计算，而不是按“数据写入到评估时间”计算，因此延迟补录的旧区间仍会判定为过期。结果同时报告写入延迟和写入后的等待时间。

负载和光伏输入是完整小时的区间电量 kWh，不是瞬时 kW。负载超过包络上界乘以容差并加绝对容差时触发重规划；光伏低于包络下界扣除相同两类容差时触发重规划。

## SOC 单位

SOC 不允许使用无单位数字：

- `unit: kWh`：`value` 直接作为可用电量，不得填写 `capacity_kwh`。
- `unit: fraction`：`value` 必须在 0 到 1，必须提供正数 `capacity_kwh`。
- `unit: percent`：`value` 必须在 0 到 100，必须提供正数 `capacity_kwh`。

`fraction` 和 `percent` 的 `capacity_kwh` 必须与计划的 `battery_context.capacity_kwh` 完全匹配，不能用调用方自报的另一容量掩盖 SOC 偏差；`kWh` 也不得超过计划容量。结果保留原始单位、容量和换算后的 kWh。

由于稳健计划的电池动作会随实际光伏和负载受限，工具使用所有声明情景在该小时结束时的 SOC 最小值和最大值作为合法轨迹范围，而不是只比较保守包络轨迹。观测超出该范围并超过 `soc_deviation_kwh` 时重规划。若计划包含电池轨迹而观测未提供 SOC，决策为 `stop`，不会用计划初始值代替实时状态。

## 输出解释

结果版本为 `hems-plan-monitor-result-v1`：

- `decision` 与 `reason_codes` 给出决策和机器可读原因。
- `comparisons` 保留观测值、计划包络、实际触发阈值、声明情景 SOC 范围和 SOC 换算过程。
- `plan_evidence` 保留计划 ID、约束集 ID、证书状态、范围、完整性问题及上游证据警告。
- `safety_boundary.device_control_permitted` 固定为 `false`。

证据警告存在时，即使声明约束仍通过，也返回 `replan` 和 `plan_evidence_warnings_present`，要求刷新证据后重建计划。收到 `replan` 后，刷新负载和光伏预测，重新运行 `build_request.py` 与 `robust_plan.py`。收到 `stop` 后先解决数据新鲜度、SOC、证书一致性或约束失败原因，不要自动扩大安全边界。

如果已根据 `references/action-manifests.md` 生成动作清单，`replan` 或 `stop` 同时表示不得继续依赖该旧清单。重新规划会产生新的计划 ID，必须重新生成并人工复核动作。

计划 ID 是无密钥 SHA-256 完整性标识，不是认证签名。能够同时改写计划和重新计算哈希的人仍可能伪造一份内部一致的计划；需要抵抗恶意修改时，应把预期计划 ID 存在独立可信位置，或在外层使用 HMAC/数字签名。

滚动更新和实时 SOC 设计参考了 [EMHASS 的 MPC 核心概念](https://github.com/davidusb-geek/emhass/blob/master/docs/main_core_concepts.md)及其[电池实时参数说明](https://github.com/davidusb-geek/emhass/blob/master/docs/cookbook/battery_aware_runtime_params.md)；本实现为本仓库独立编写，并采用更严格的显式单位和停止状态。
