# 预测评估

使用 `scripts/forecasting/evaluate.py` 对比已保存预测与实际功率，只依赖 Python 标准库。

输入包含 `model`、`actual` 和 `forecast`。光伏点使用 `pv_power`；负载点必须包含有序的 `p10`、`p50`、`p90`。光伏单位保持 W，负载保持 kW，不自动换算。

```bash
python scripts/forecasting/evaluate.py --input evaluation.json --output evaluation-result.json
```

时间戳必须唯一、严格递增、对齐整点、带 UTC 偏移，并且两个列表使用完全相同的偏移。允许缺点，因为结果会报告未匹配时间。

误差定义为 `预测-实际`：

- MAE：平均绝对误差。
- RMSE：均方根误差。
- WAPE：`100 * sum(abs(error)) / sum(abs(actual))`；实际值总和为零时返回 `null`。
- Bias：平均有符号误差，正值表示高估。
- `hourly_errors`：逐时间点实际值、中心预测、误差和绝对误差。

负载还报告 P10-P90 覆盖率及 q=0.1/0.5/0.9 的 pinball loss。覆盖率范围为 0 到 1。

匹配采用时间戳精确交集。`alignment_ratio` 是匹配点数除以并集点数。至少两个匹配点且对齐率不低于 0.8 时，`sufficient_for_evaluation` 才为真；这只表示基本可计算，不代表具有统计代表性。
