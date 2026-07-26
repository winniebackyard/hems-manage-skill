# 家庭能源调度优化

该工具生成确定性的 24 小时建议计划，不连接或控制设备。执行建议前必须核对设备保修、备用容量、当地上网规则和最新实测状态。

```bash
python scripts/optimization/optimize.py --input request.json --output result.json
```

输入版本为 `hems-optimization-v1`；结果版本为 `hems-optimization-result-v1`。根对象、电池、约束和可转移负载中的未知字段会被拒绝。

`load_kwh`、`pv_kwh`、`import_price_per_kwh` 等曲线必须各有 24 个有限非负数，每项代表一个本地整点小时。电量单位为 kWh，功率限制为 kW，电价为币种/kWh。调用方负责币种和时区一致。

`export_price_per_kwh` 可省略，默认全时段为零。`battery`、`shiftable_loads` 和 `constraints` 可选；没有电池时不进行电池调度。电池 SOC 边界默认为 0 和容量，充放电效率默认 0.95，期末 SOC 默认等于初始 SOC。

`constraints` 支持以下站点级硬边界：

- `max_grid_import_kw`、`max_grid_export_kw`：全天统一购电/上网功率上限。
- `max_grid_import_kw_by_hour`、`max_grid_export_kw_by_hour`：各含 24 个非负 kW 值的逐时上限。
- 同一方向同时提供统一值和逐时值时，每小时取两者较小值，结果写入 `effective_max_grid_import_kw` 或 `effective_max_grid_export_kw`。
- `allow_grid_charging`：是否允许从电网给电池充电。

`site_power_kw` 使用“购电为正、上网为负”的符号约定。每个小时同时返回实际购售电、有效边界及是否满足；`constraints.violations` 保留方向、小时、实际值、边界和超限值。

原始负载曲线必须已经包含可转移设备在原始启动时间的负载。任务功率恒定、持续整数小时、不得跨午夜，并必须完全落入合法时间窗。

结果包括：

- `hourly`：负载、光伏、电价、充放电、期末 SOC、购售电、站点净功率和逐时边界。
- `load_shift_recommendations`：原始和建议启动时间、时长、功率及是否移动。
- `comparison.before/after`：优化前后费用、峰值及自发自用率。
- `constraints`：请求限制及电网功率上限是否满足。
- `warnings`：设备缺失、无光伏、限制不可行或期末 SOC 未满足。

可转移负载逐个枚举合法启动时间，依次最小化逐时进出口总超限、最大单点超限、净费用、购电峰值和启动时间。电池优先存储可用于后续负载或期末 SOC 的光伏富余；只有低价充电经过往返效率后仍有收益且未来光伏未占用容量时，才考虑电网充电。若上网边界要求吸收更多光伏，电池可在功率和 SOC 边界内增加充电。

这是透明启发式算法，不是混合整数全局最优。它按顺序优化任务、把预测当成准确值、无法表达亚小时峰值，也没有电池衰减成本模型。工具没有声明光伏限发设备时，不会为了让上网约束“通过”而虚构限发；没有物理消纳去路的剩余上网功率会明确标记为不可行。

逐时双向边界与显式符号约定参考了 [EMHASS 的网侧功率变量和上下限](https://github.com/davidusb-geek/emhass/blob/master/src/emhass/optimization.py)以及 [S2 JSON 的 PEBC 功率包络](https://github.com/flexiblepower/s2-json/blob/main/schemas/PEBC.PowerEnvelopeElement.schema.json)；物理硬边界与经济偏好分离的原则参考了 [FlexMeasures commitments](https://github.com/FlexMeasures/flexmeasures/blob/main/documentation/concepts/commitments.rst)。本实现为本仓库独立编写。
