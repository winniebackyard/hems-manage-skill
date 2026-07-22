# 能量平衡与时序质量

能量核算前运行 `scripts/timeseries/validate.py`，确认 `workflow_readiness.reconciliation.ready`，再运行 `scripts/timeseries/reconcile.py`。两者与时序分析共享同一个区间构造器，必须对同一输入得到相同的通道电量和分析小时数。

```bash
python scripts/timeseries/validate.py --input measurements.json
python scripts/timeseries/reconcile.py --input measurements.json
```

六个方向功率通道为 `pv_w`、`battery_discharge_w`、`grid_import_w`、`load_w`、`battery_charge_w`、`grid_export_w`。字段缺失或 `null` 表示缺测，数值 0 表示有效零；未安装设备应通过 `site_capabilities` 声明，规则见 `references/data-contracts.md`。

```text
残差 = 光伏 + 电池放电 + 电网购电 - 负载 - 电池充电 - 电网上网
```

仅完整、无冲突且时长符合预期的区间参与平衡。负方向功率、超过死区的同时购售电、同时充放电或拓扑矛盾属于冲突。间断和异常区间整段排除，不插值。

置信度综合有效区间比例、最小通道覆盖率、排序、重复、冲突和归一化残差，分为 `high`、`medium`、`low`、`insufficient`。这是确定性数据质量指标，不是统计置信区间。残差方向只能提供排查候选；时钟偏移、仪表偏差、转换损耗和测量边界差异也可能产生同类现象。
