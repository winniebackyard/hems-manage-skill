# 家庭能源调度优化

该工具生成确定性的 24 小时建议计划，不连接或控制设备。执行建议前必须核对设备保修、备用容量、当地上网规则和最新实测状态。

```bash
python scripts/optimization/optimize.py --input request.json --output result.json
```

输入版本为 `hems-optimization-v1`；结果版本为 `hems-optimization-result-v1`。根对象、电池、约束和可转移负载中的未知字段会被拒绝。

`load_kwh`、`pv_kwh`、`import_price_per_kwh` 等曲线必须各有 24 个有限非负数，每项代表一个本地整点小时。电量单位为 kWh，功率限制为 kW，电价为币种/kWh。调用方负责币种和时区一致。

`export_price_per_kwh` 可省略，默认全时段为零。`battery`、`shiftable_loads` 和 `constraints` 可选；没有电池时不进行电池调度。电池 SOC 边界默认为 0 和容量，充放电效率默认 0.95，期末 SOC 默认等于初始 SOC。

原始负载曲线必须已经包含可转移设备在原始启动时间的负载。任务功率恒定、持续整数小时、不得跨午夜，并必须完全落入合法时间窗。

结果包括：

- `hourly`：负载、光伏、电价、充放电、期末 SOC、购售电。
- `load_shift_recommendations`：原始和建议启动时间、时长、功率及是否移动。
- `comparison.before/after`：优化前后费用、峰值及自发自用率。
- `constraints`：请求限制及电网功率上限是否满足。
- `warnings`：设备缺失、无光伏、限制不可行或期末 SOC 未满足。

可转移负载逐个枚举合法启动时间，依次最小化电网功率超限、净费用、购电峰值和启动时间。电池优先存储可用于后续负载或期末 SOC 的光伏富余；只有低价充电经过往返效率后仍有收益且未来光伏未占用容量时，才考虑电网充电。

这是透明启发式算法，不是混合整数全局最优。它按顺序优化任务、把预测当成准确值、无法表达亚小时峰值，也没有电池衰减成本模型。不可行限制会被报告，不会偷偷修改负载或违反电池边界。
