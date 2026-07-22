# 时序数据分析

预测或优化前，先运行 `scripts/timeseries/validate.py`，再使用 `scripts/analyze_timeseries.py` 分析区间测量。输入契约、区间语义、拓扑和任务准入见 `references/data-contracts.md`。

```bash
python scripts/timeseries/validate.py --input measurements.json
python scripts/analyze_timeseries.py --input measurements.json
```

功率点使用 `left_endpoint_average` 语义。最后一点只有明确提供 `period_end` 时才积分；没有 `period_end` 时，分析周期止于最后时间戳，不推测最后区间。跨数据间断的区间整段排除，不插值。

输出包括实际参与分析的区间数和小时数、各通道电量、各通道覆盖小时数、峰值、基础负载、负载率、费用、性能指标、异常和任务准入状态。缺测通道只计算其有证据覆盖的区间；依赖完整通道的自发自用率、能量平衡等指标返回 `null` 并产生警告，不得按零补齐。

`period.end - period.start` 不一定等于 `analyzed_hours`，因为中间间断会被排除。比较不同周期时优先使用 `analyzed_hours` 和通道覆盖率，不要仅根据首尾时间判断数据完整度。
