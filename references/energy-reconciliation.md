# 能量平衡与时序质量

能量核算前运行 `scripts/timeseries/validate.py`；六个方向功率通道齐全时，再运行 `scripts/timeseries/reconcile.py`。两者只使用 Python 标准库。

时间戳必须带 UTC 偏移。功率单位为 W，是左端点开始至下一时间点的区间平均值。六个字段为 `pv_w`、`battery_discharge_w`、`grid_import_w`、`load_w`、`battery_charge_w`、`grid_export_w`。字段缺失或为 `null` 表示缺测，数值 0 表示有效实测零，二者不能混淆。

```bash
python scripts/timeseries/validate.py --input measurements.json
python scripts/timeseries/reconcile.py --input measurements.json
```

校验报告包含原始顺序、重复时间戳、预期间隔、数据间断、各字段有效/零/缺失/无效计数、覆盖率及符号冲突。负方向功率、同时购售电、同时充放电属于符号冲突。

只有满足以下条件的区间参与平衡：时长在容差内、端点不重复、左端点六通道均为有限值且不存在符号冲突。输入未排序会降低置信度，但计算按时间顺序进行。

```text
残差 = 光伏 + 电池放电 + 电网购电 - 负载 - 电池充电 - 电网上网
```

功率乘区间小时并除以 1000 得到 kWh。最后一个点没有后续时长，不积分；间断和异常区间整段排除，不插值。

置信度综合有效区间比例、最小通道覆盖率、排序、重复、符号冲突和归一化残差，分为 `high`、`medium`、`low`、`insufficient`。它是确定性数据质量指标，不是统计置信区间。残差方向只能提供排查候选，时钟偏移、仪表偏差、转换损耗和测量边界差异也可能产生相同现象。
