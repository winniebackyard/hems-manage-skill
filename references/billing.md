# 家庭电费计算

`scripts/billing/calculate_bill.py` 使用 Python 标准库确定性计算分项电费，不联网获取电价。调用方必须提供有来源且适用于账期的费率。

```bash
python scripts/billing/calculate_bill.py --input bill.json
python scripts/billing/calculate_bill.py --input - --output result.json
```

## 输入契约

根对象包含 `schema_version`、`currency`、`points` 和 `tariff`。当前输入版本为 `hems-billing-v1`。输入、计费项和嵌套费率中的未知字段一律拒绝，避免拼写错误被静默忽略。

每个 point 表示已经积分的区间购售电量；缺少 `import_kwh` 或 `export_kwh` 表示该方向为零。数值必须有限且非负，时间戳必须带 `Z` 或 UTC 偏移，重复时间戳会被拒绝。

```json
{
  "schema_version": "hems-billing-v1",
  "currency": "CNY",
  "points": [
    {
      "timestamp": "2026-07-01T09:00:00+08:00",
      "import_kwh": 3.2,
      "export_kwh": 0.4,
      "demand_kw": 5.1
    }
  ],
  "tariff": {
    "time_of_use": [
      {
        "name": "peak",
        "days": [1, 2, 3, 4, 5],
        "start": "08:00",
        "end": "22:00",
        "import_rate_per_kwh": 1.1,
        "export_rate_per_kwh": 0.3
      }
    ],
    "import_rate_per_kwh": 0.6,
    "export_rate_per_kwh": 0.2,
    "fixed_charges": [{"name": "monthly service", "amount": 12}],
    "demand_charge": {
      "name": "monthly peak",
      "rate_per_kw": 8,
      "minimum_billable_kw": 0
    },
    "tax_rate": 0.06
  }
}
```

`days` 使用 ISO 星期编号，周一为 1。跨午夜时段归属于开始日；时段左闭右开且不得重叠。固定费用每个账期应用一次。税率必须在 0 到 1 之间；当前税基为购电、固定费用和需量费用，不含上网抵扣。

阶梯电价使用 `tiers` 替代 `time_of_use`。阈值累计且严格递增，最后一档 `up_to_kwh` 必须为 `null`。两种计价方式不能同时配置。

结果版本为 `hems-bill-v1`，包含币种、周期、购售电量、费用明细、小计、税、总额、覆盖率、假设和警告。缺少费率不会默认为零，对应电量不计费并产生 `bill_total_is_partial`。该结果是所提供规则的模拟，不自动等同于供电公司的正式账单。
