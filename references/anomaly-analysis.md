# 规则式异常分析

这些工具只适用于带时间戳的区间平均测量。告警只表示配置规则被触发，不是对设备、线路、天气或用户行为的远程诊断。

时间戳必须唯一、符合 ISO 8601 且带 UTC 偏移；功率单位为非负 W。运行：

```bash
python scripts/analytics/detect_anomalies.py --input measurements.json
python scripts/analytics/compare_periods.py --input comparison.json
```

两条命令都支持 `--output report.json`。阈值可通过输入中的 `thresholds` 覆盖。超过中位采样间隔 1.5 倍（容差一分钟）的间断会切断连续区间。

| 代码 | 默认规则 | 必需证据 |
| --- | --- | --- |
| `night_baseload_drift` | 夜间 P10 中位数至少 50 W，且比基线高 30% | 00:00-05:00 的 `load_w` 和显式基线或至少两个日期夜晚 |
| `sustained_high_load` | `load_w >= 3000 W` 持续至少 120 分钟 | `load_w` 实测 |
| `sensor_freeze` | 通道变化不超过 0.01 W，持续至少 180 分钟 | 连续通道实测 |
| `pv_daytime_zero` | 09:00-16:00 的 `pv_w <= 1 W` 持续至少 120 分钟 | `pv_w` 实测，不推断辐照 |
| `pv_clipping_candidate` | 至少 3 点、60 分钟位于日最大值 1% 内，且日最大值至少 500 W | 白天 `pv_w` 实测 |
| `energy_flow_residual` | 点残差同时超过 100 W 和负载的 5%，持续至少 30 分钟 | 每个样本六个功率通道齐全 |

```text
残差 = 光伏 + 电网购电 + 电池放电 - 负载 - 电网上网 - 电池充电
```

缺失通道不会当作实测零。判断故障前，先检查时间同步、仪表位置、符号约定、遗漏通道和传感器状态。白天光伏为零还需要辐照/天气证据；平顶曲线还需要逆变器额定值和 DC/AC 设计证据。

周期对比可按分析小时/24 或显式 `days` 归一化；`normalize_by_days=false` 时比较原始总量。峰值和 P10 基础负载始终保持 W，不按天除。每项结果包含基线、对比值、绝对/百分比变化、单位和证据覆盖率。基线为零时百分比变化为 `null`。电价覆盖率不足 1 时，费用不能视为完整。
