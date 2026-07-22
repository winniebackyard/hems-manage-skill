# 家庭电费计算

`scripts/billing/calculate_bill.py` 使用 Python 标准库确定性计算分项电费，不会联网获取电价。

```bash
python scripts/billing/calculate_bill.py --input bill.json
python scripts/billing/calculate_bill.py --input - --output result.json
```

## 输入契约

根对象必须包含 `currency`、`points` 和 `tariff`。每个 point 表示已经积分的区间购电/售电量；缺少 `import_kwh` 或 `export_kwh` 表示零。数值必须有限且非负，时间戳必须带 `Z` 或 UTC 偏移，重复时间戳会被拒绝。

```json
{
  "currency": "CNY",
  "points": [{"timestamp": "2026-07-01T09:00:00+08:00", "import_kwh": 3.2, "export_kwh": 0.4, "demand_kw": 5.1}],
  "tariff": {
    "time_of_use": [{"name": "peak", "days": [1,2,3,4,5], "start": "08:00", "end": "22:00", "import_rate_per_kwh": 1.1, "export_rate_per_kwh": 0.3}],
    "import_rate_per_kwh": 0.6,
    "export_rate_per_kwh": 0.2,
    "fixed_charges": [{"name": "monthly service", "amount": 12}],
    "demand_charge": {"name": "monthly peak", "rate_per_kw": 8, "minimum_billable_kw": 0},
    "tax_rate": 0.06
  }
}
```

`days` 使用 ISO 星期编号，周一为 1。跨午夜时段归属于开始日。时段为左闭右开且不得重叠。`fixed_charges` 每个计费周期只应用一次；税率必须在 0 到 1 之间。上网收益降低账单总额，但不降低税基。

阶梯电价使用 `tiers` 代替 `time_of_use`。阈值累计且严格递增，最后一档 `up_to_kwh` 必须为 `null`。两种计价方式不能同时配置。

成功结果包含币种、周期、购售电量、费用和抵扣明细、小计、税、总额、覆盖率、假设及警告。缺失电价不会被默认为零，对应电量不计费并产生 `bill_total_is_partial`。校验失败输出 `status: "error"`，退出码为 2。
