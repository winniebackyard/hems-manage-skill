# 数据契约与任务准入

在分析、核算、计费或优化前先校验输入。不得忽略未知字段，不得把缺测、未安装和实测零混为一谈。当前输入版本如下：

- 时序：`hems-timeseries-v1`
- 计费：`hems-billing-v1`
- 优化：`hems-optimization-v1`
- 初步选型：`hems-sizing-v1`

输入可以暂时省略 `schema_version` 以兼容旧调用；提供时必须完全匹配。所有新样例和集成都应显式填写版本。每个结果都返回自己的输出 `schema_version` 和 `input_schema_version`。

## 时序区间

`interval_semantics` 固定为 `left_endpoint_average`：某点的功率表示从该时间戳开始，到下一时间戳结束的区间平均功率。最后一点只有在根对象提供晚于它的 `period_end` 时才积分；禁止用推测的中位间隔自动延长最后一点。

功率单位固定为 W，电量由 `W * hour / 1000` 得到 kWh。时间戳和 `period_end` 必须是带 UTC 偏移的 ISO 8601 时间。跨间断区间不得积分或插值。

## 家庭拓扑

使用 `site_capabilities` 区分未安装与缺测：

```json
{
  "pv": "installed",
  "battery": "absent",
  "grid_export": "metered"
}
```

- `pv`、`battery`：`installed`、`absent` 或 `unknown`。
- `grid_export`：`metered`、`unmetered`、`not_applicable` 或 `unknown`。
- 声明为 `absent` 或 `not_applicable` 的通道可省略，并记录为 `not_applicable`，不会伪装成实测零。
- 拓扑声明与超过 `flow_deadband_w` 的非零读数冲突时，报告 `capability_contradiction`。
- `flow_deadband_w` 只用于容忍仪表噪声下的微小双向流，不会改写原始读数。

## 准入状态

`scripts/timeseries/validate.py` 返回 `workflow_readiness`，分别报告分析、平衡核算、计费、负载预测历史和优化是否就绪，并列出原因。`valid` 只表示完整时序契约通过；单点且没有 `period_end` 的数据返回 `insufficient_interval_data`，不能进入能量分析。

即使某个工具允许输出部分结果，也必须保留通道覆盖时长、警告和不可计算指标的 `null`，不得把缺失通道按零纳入比例或能量平衡。

## 来源证据

真实数据适配器使用 `provenance` 保存来源类型和 ID、通道映射、单位换算、记录数量、质量计数、警告及导入后的准入摘要。分析结果必须保留或引用这份证据；不得只复制数值而丢失来源和转换方法。导入规则见 `references/ingestion.md`。
