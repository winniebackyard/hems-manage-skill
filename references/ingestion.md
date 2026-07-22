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

输入采用 Home Assistant `/api/history/period/<timestamp>` 返回的“每个实体一个状态数组”结构。只导入功率测量；不要把 `state_class: total` 或 `total_increasing` 的累计 kWh 状态映射为 W。

映射中的 `channels.*.source` 填实体 ID。必须配置 `resample.start`、`end`、`interval_minutes` 和 `max_age_minutes`。适配器使用“带最大时效的前值保持”：只采用采样时刻之前最近的状态，超过最大时效时保留为缺测，不无限延长旧状态。观察到的 `unit_of_measurement` 与映射单位不一致时立即报错。

结果的 `provenance` 保存来源 ID、通道映射、单位换算、输入/输出数量、缺测和过期计数、警告及准入摘要。导入成功不代表数据质量通过；继续检查 `provenance.validation_summary` 和完整校验报告。
