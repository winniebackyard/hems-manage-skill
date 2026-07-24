# 电费账单提取规范

本 Skill 不在 Python 脚本中绑定 OCR 或视觉模型。图片、扫描 PDF 和截图由宿主环境的 VLM/OCR 读取；Skill 只接收结构化字段，并用确定性脚本重算和核验。

## 工作流

1. 读取账单原图或 PDF，不使用记忆中的旧账单替代当前附件。
2. 按下方字段提取 JSON。保留原始单位，不把缺失字段推测为零。
3. 对模糊、遮挡或识别置信度低的字段，标记为待确认并向用户核对。
4. 将确认后的 JSON 传给 `scripts/billing/audit_bill_summary.py`。
5. 回答时区分账单声明值、脚本重算值和不一致项。

## 提取字段

```json
{
  "currency": "CNY",
  "billing_period": {
    "start": "2026-06-01",
    "end": "2026-06-30"
  },
  "energy_bands": [
    {
      "name": "peak",
      "import_kwh": 100,
      "import_rate_per_kwh": 1.0,
      "export_kwh": 0,
      "export_rate_per_kwh": null
    }
  ],
  "fixed_charges": [
    {"name": "基本电费", "amount": 10}
  ],
  "demand_charge": {
    "name": "最大需量费",
    "demand_kw": 5,
    "rate_per_kw": 8
  },
  "tax_rate": 0.1,
  "declared": {
    "import_kwh": 100,
    "export_kwh": 0,
    "import_charge": 100,
    "export_credit": 0,
    "subtotal": 150,
    "tax": 15,
    "total": 165
  },
  "meter": {
    "start_kwh": 1000,
    "end_kwh": 1100,
    "multiplier": 1
  },
  "tolerances": {
    "energy_kwh": 0.01,
    "amount": 0.01
  }
}
```

除 `currency`、`billing_period` 和非空 `energy_bands` 外，其余字段按账单实际内容提供。某分时电量存在但单价不可见时，省略对应 `*_rate_per_kwh`，不要填零。没有需量费时省略 `demand_charge`，没有表底数时省略 `meter`。

## 提取约束

- 金额、小计、税费和总额必须按账单原文提取，不自行修正后再放入 `declared`。
- 峰、平、谷、尖峰等名称保留账单原文；同一账单内名称必须唯一。
- `tax_rate` 使用小数，例如 6% 写为 `0.06`。
- 日期统一为 `YYYY-MM-DD`；无法确定完整日期时先询问用户，不虚构日期。
- OCR 识别的千位分隔符、小数点、负号和单位必须结合版面复核。
- 不把月度汇总电量伪造成逐时数据。只有真实区间数据才能交给 `calculate_bill.py`。

## 结果解释

- `matched`：已提供的账单声明值均在容差内通过核验。
- `mismatch`：至少一个声明值、表底电量或重算金额不一致。
- `recalculated_only`：缺少可核验的声明值，只完成重算。
- `coverage` 小于 1：部分电量缺少单价，重算总额不完整。
- `warnings` 是机器可读问题代码，回答时应翻译成用户可理解的说明。

账单图片仅是输入证据，不应自动写入长期记忆。只有用户明确要求保存稳定偏好或长期电价规则时，才交由宿主的记忆机制处理。
