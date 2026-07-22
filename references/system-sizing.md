# 家庭光伏与电池初步容量估算

该计算器只提供确定性的第一轮估算，不是工程设计或安装规格。当地电气规范、结构与遮挡、设备兼容、保护、线缆、散热、浪涌、电价和标准产品规格必须由合格设计人员确认。

```bash
python scripts/sizing/system_sizing.py --input request.json
```

输入可来自 JSON 文件或标准输入，`--output result.json` 写入文件。输入版本为 `hems-sizing-v1`，结果版本为 `hems-sizing-result-v1`。成功退出码为 0；输入/输出错误返回 `status: "error"`，退出码为 2。比例使用小数，例如 14% 写作 `0.14`，未知字段会被拒绝。

| 字段 | 单位 | 必需 | 默认值 |
| --- | --- | --- | --- |
| `daily_energy_kwh` | kWh/天 | 是 | - |
| `peak_load_kw` | kW AC | 是 | - |
| `peak_sun_hours` | 小时/天 | 是 | - |
| `system_loss_fraction` | 比例 | 否 | 0.14 |
| `target_pv_coverage_fraction` | 比例 | 否 | 1.0 |
| `battery_backup_hours` | 小时 | 否 | 0 |
| `battery_depth_of_discharge_fraction` | 比例 | 否 | 0.8 |
| `battery_efficiency_fraction` | 比例 | 否 | 0.9 |

```text
光伏 kWp = 日用电量 * 目标覆盖率 / (峰值日照小时 * (1-系统损耗))
交流备电量 kWh = 峰值负载 kW * 备电小时
电池可用量 kWh = 交流备电量 / 电池效率
电池标称量 kWh = 电池可用量 / 放电深度
逆变器最低连续功率 kW = 峰值负载 kW
```

`battery_backup_hours=0` 表示不配置电池。假设峰值负载在整个备电期间持续存在，通常偏保守；详细设计应替换为关键负载曲线。结果向上取整到 0.01 单位。逆变器结果只覆盖连续功率，不包含电机启动浪涌。
