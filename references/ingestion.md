# 真实数据导入

使用 `scripts/ingestion/normalize.py` 将已导出的 CSV 或 Home Assistant REST 历史 JSON 转换为 `hems-timeseries-v1`。适配器只读取本地文件，不连接 Home Assistant，也不接收或保存访问令牌。

```bash
python scripts/ingestion/normalize.py --input meter.csv --mapping mapping.json --output measurements.json
python scripts/timeseries/validate.py --input measurements.json
```

Windows 上使用 IANA 时区名称解析无偏移时间戳时，先安装根目录 `requirements.txt`。如果源时间戳已经带 `Z` 或 UTC 偏移，则不需要时区数据库。

## CSV 映射

```json
{
  "schema_version": "hems-ingestion-mapping-v1",
  "source_type": "csv",
  "source_id": "main-meter-export",
  "timestamp": {
    "field": "time",
    "format": "iso8601",
    "timezone": "Asia/Shanghai"
  },
  "channels": {
    "load_w": {"source": "load_kw", "unit": "kW"},
    "pv_w": {"source": "pv_w", "unit": "W"},
    "grid_import_w": {"source": "import_w", "unit": "W"}
  },
  "site_capabilities": {
    "pv": "installed",
    "battery": "absent",
    "grid_export": "not_applicable"
  },
  "expected_interval_minutes": 60,
  "final_interval_minutes": 60
}
```

`format` 可为 `iso8601` 或 Python `strptime` 格式。无 UTC 偏移的时间戳必须配置 IANA `timezone`；夏令时回拨产生的歧义时间会被拒绝，调用方必须提供明确偏移。`unit` 仅接受 `W`、`kW` 或 `MW`，统一转换为 W。

最后一个 CSV 点不会自动延长。使用 `period_end` 指定绝对结束时间，或使用 `final_interval_minutes` 明确最后区间时长，两者不能同时填写。

## Home Assistant 历史 JSON

输入采用 Home Assistant `/api/history/period/<timestamp>` 返回的“每个实体一个状态数组”结构。瞬时功率与累计电能必须显式区分：

- 功率传感器省略 `measurement` 或填写 `power`，单位仅接受 `W`、`kW`、`MW`。若实际元数据是 `device_class: energy` 或 `state_class: total/total_increasing`，适配器拒绝将其当作瞬时功率。
- 累计电能传感器填写 `measurement: cumulative_energy`，单位仅接受 `Wh`、`kWh`、`MWh`，且实际元数据必须同时包含 `device_class: energy` 和 `state_class: total/total_increasing`。

```json
{
  "source_type": "home_assistant_history",
  "source_id": "home-assistant-local",
  "channels": {
    "grid_import_w": {
      "source": "sensor.grid_import_energy",
      "unit": "kWh",
      "measurement": "cumulative_energy"
    }
  },
  "resample": {
    "start": "2026-01-01T00:00:00Z",
    "end": "2026-01-02T00:00:00Z",
    "interval_minutes": 60,
    "max_age_minutes": 60
  }
}
```

累计电能通过相邻区间边界读数差换算为该区间平均 W。区间内出现读数倒退或电表复位时，该区间保留为缺测并记录 `cumulative_energy_resets_were_preserved_as_missing`；工具不会假定复位点为零，也不会制造巨大功率尖峰。若一次正向电量变化的两个实际读数相隔超过一个输出区间，无法确定电量属于哪个小时，该区间同样保留为缺测并记录 `cumulative_energy_changes_spanning_multiple_intervals_were_preserved_as_missing`。

累计读数没有变化时可以按阶梯状态得到零增量；有变化时仍按实际状态更新时间归属。调用方应选择与仪表更新频率和时间边界相符的 `interval_minutes`，并检查 `ambiguous_energy_timing_by_channel`。

映射中的 `channels.*.source` 填实体 ID。必须配置 `resample.start`、`end`、`interval_minutes` 和 `max_age_minutes`。适配器使用“带最大时效的前值保持”：只采用采样时刻之前最近的状态，超过最大时效时保留为缺测，不无限延长旧状态。观察到的 `unit_of_measurement` 与映射单位不一致时立即报错。

结果的 `provenance` 保存来源 ID、通道映射、单位换算、输入/输出数量、缺测和过期计数、警告及准入摘要。导入成功不代表数据质量通过；继续检查 `provenance.validation_summary` 和完整校验报告。

该语义设计参考了 [has-marstek-local-api 的 Home Assistant energy management skill](https://github.com/taurgis/has-marstek-local-api/blob/main/.agent/skills/homeassistant-energy-management/SKILL.md) 对功率、累计电能、导入和导出的严格区分；本实现为本仓库独立编写。
