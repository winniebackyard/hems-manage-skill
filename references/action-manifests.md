# 计划绑定的建议执行清单

稳健计划通过后，使用动作清单把电池充放电和可转移负载建议转换为可审阅、可追踪的人工交接项。清单只描述建议，不解析硬件地址，不连接设备，也不证明外部动作真实发生。

## 内容

- 准入条件与策略字段
- 输出标识与状态转换
- 使用顺序与证据边界
- 设计来源

```bash
python scripts/planning/build_action_manifest.py \
  --input action-manifest-request.json \
  --output action-manifest.json
```

## 准入条件

输入版本为 `hems-action-manifest-v1`，未知字段会被拒绝。`plan` 必须满足：

- 是状态为 `ok`、模式为 `advisory_only` 的 `hems-robust-planning-result-v1`。
- 计划 ID 和约束集 ID 可重新计算且匹配。
- `robustness_certificate.status` 和 `constraint_status` 均为 `passed`。
- 证书中的逐情景进出口、综合电网边界和期末 SOC 明细均通过，情景 ID 与汇总一致。
- `evidence_warnings_present` 为 `false` 且 `evidence_warnings` 为空。
- 包含 24 个与 `planning_context.start`、IANA 时区和小时索引一致的时间戳，`interval_minutes` 固定为 60；夏令时按绝对小时推进后再转换为当地时间。

证书为 `passed_with_evidence_warnings` 时先刷新预测并重建计划，不得把有证据警告的计划转换为动作。

请求结构如下；`plan` 位置必须放入完整稳健规划结果：

```json
{
  "schema_version": "hems-action-manifest-v1",
  "plan": {},
  "generated_at": "2026-01-08T00:00:00+08:00",
  "policy": {
    "home_mode": "home",
    "confirmation_policy": "always",
    "quiet_hours": {
      "start_hour": 22,
      "end_hour": 7
    },
    "quiet_hour_exempt_targets": [],
    "vacation_exempt_targets": [],
    "action_expiry_minutes": 60,
    "minimum_action_kwh": 0.001
  }
}
```

## 策略字段

| 字段 | 默认值 | 规则 |
| --- | --- | --- |
| `home_mode` | `home` | 可选 `home`、`away`、`night`、`vacation`。只有 `vacation` 自动阻止未豁免的可转移负载；其余模式保留为审计上下文 |
| `confirmation_policy` | `always` | `always` 要求所有未阻止动作确认；`risky_only` 仅允许低风险充电建议跳过确认 |
| `quiet_hours` | `null` | 以本地整点表示，可跨午夜；与可转移负载持续时间重叠时阻止动作 |
| `quiet_hour_exempt_targets` | `[]` | 明确允许在安静时段运行的逻辑目标 ID |
| `vacation_exempt_targets` | `[]` | 明确允许在假期模式运行的逻辑目标 ID |
| `action_expiry_minutes` | `60` | 1 到 60 分钟；到期后未开始动作只能转为 `expired` |
| `minimum_action_kwh` | `0.001` | 小于该阈值的电池建议不生成动作 |

默认使用 `confirmation_policy: always`。豁免列表必须由用户或现场策略明确给出，不得根据设备名称猜测。

## 输出与标识

结果版本为 `hems-action-manifest-result-v1`：

- `source_plan` 保存计划 ID、约束集 ID、证书状态、证书范围、规划起点和 IANA 时区。
- `actions[*].target.id` 是规划中的逻辑 ID，`identifier_scope` 固定为 `logical_plan_identifier`，不是实体 ID、IP 地址或控制点。
- `actions[*].plan_hour_index` 和 `duration_hours` 把动作绑定到计划小时及完整持续时间；安静时段按规划时区的当地小时重新核对。
- 可转移负载的电量必须与功率乘持续时间一致，并只容许上游各自保留 6 位小数产生的量化误差。
- `action_id` 绑定计划、约束集、逻辑目标、操作、小时索引、持续时间、时间和电量。
- `manifest_id` 覆盖完整清单；状态更新产生新清单，并把前一版本写入 `parent_manifest_id`。
- `preconditions` 和 `reversal_guidance` 是人工检查与恢复提示，不是自动联锁。
- `safety_boundary.device_control_permitted` 固定为 `false`。

SHA-256 标识用于发现意外改动和错配，不是数字签名。能够修改内容并重新计算哈希的人仍可伪造内部一致的清单。

## 状态转换

初始状态由生成时刻和策略决定：

- `proposed`：尚未到期且没有策略冲突。
- `blocked`：与安静时段或假期模式冲突。
- `expired`：生成时已经超过动作到期时间。

允许的后续转换：

| 当前状态 | 允许的下一状态 |
| --- | --- |
| `proposed` | `approved`、`rejected`、`revoked`；到达 `expires_at` 后可转为 `expired` |
| `proposed` 且无需确认 | 还可直接转为 `started` |
| `approved` | `started`、`revoked`、`expired` |
| `started` | `succeeded`、`aborted` |

`blocked`、`expired`、`rejected`、`revoked`、`succeeded` 和 `aborted` 都是终止状态。不得跳过确认、在计划时间前开始，或在未开始时直接声称成功。

使用以下命令记录一次状态更新：

```bash
python scripts/planning/update_action_status.py \
  --input action-status-request.json \
  --output action-manifest-updated.json
```

请求版本为 `hems-action-status-update-v1`：

```json
{
  "schema_version": "hems-action-status-update-v1",
  "manifest": {},
  "update": {
    "action_id": "sha256:...",
    "status": "succeeded",
    "timestamp": "2026-01-08T10:10:00+08:00",
    "evidence": {
      "source": "operator observation",
      "reference": "ticket-123",
      "observed_state": "requested logical state observed",
      "note": "optional"
    }
  }
}
```

每次更新都必须提供非空 `source` 和 `reference`；`succeeded` 还必须提供 `observed_state`。这些字段仍标记为 `caller_supplied_unverified`，只证明调用方提交了声明，不证明传感器可信、设备确实执行或目标映射正确。

更新必须按整个清单的时间顺序提交，`timestamp` 不得早于 `manifest.last_updated_at`；`expired` 不能在 `expires_at` 前提交。更新器会依据规划起点、IANA 时区、小时索引、持续时间和策略重新计算阻止原因，并检查逻辑目标、动作 ID、状态历史、汇总、安全边界和证据边界。即使有人修改清单并重新计算哈希，也不能删除安静时段/假期阻止原因或把 `device_control_permitted` 改为 `true` 后继续更新。

## 使用顺序

1. 运行稳健规划并检查证书、警告、计划 ID 和约束集 ID。
2. 生成动作清单，逐项核对逻辑目标、时间、电量、策略阻止原因、确认要求和恢复提示。
3. 在外部执行前由人员确认现场状态、本地保护和目标映射；本 Skill 不执行该步骤。
4. 每个完整小时运行计划监测器。收到 `replan` 或 `stop` 后停止依赖旧清单；新计划会产生新的计划 ID 和清单。
5. 仅根据带来源和引用的观察记录状态。不要把 `succeeded` 当作经过本 Skill 独立验证的执行结果。

## 设计来源

- 事件 ID、时间窗、目标和类型化负载语义参考 [OpenLEADR `event.rs`](https://github.com/OpenLEADR/openleadr-rs/blob/main/openleadr-wire/src/event.rs) 与 [`interval.rs`](https://github.com/OpenLEADR/openleadr-rs/blob/main/openleadr-wire/src/interval.rs)。
- 指令与约束绑定、执行时间和状态更新参考 [S2 JSON `PEBC.Instruction`](https://github.com/flexiblepower/s2-json/blob/main/messages/PEBC.Instruction.schema.json) 与 [`InstructionStatusUpdate`](https://github.com/flexiblepower/s2-json/blob/main/messages/InstructionStatusUpdate.schema.json)。
- 显式停止路径和逐步跟踪思路参考 [Home Assistant script helper](https://github.com/home-assistant/core/blob/dev/homeassistant/helpers/script.py)。
- 家庭模式、确认策略、安静时段、干运行计划和反向操作提示参考 [CoWork-OS smart-home-brain skill](https://github.com/CoWork-OS/CoWork-OS/blob/main/resources/skills/usecase-smart-home-brain/SKILL.md)。

本实现独立采用本仓库的 JSON 契约和建议性边界，不实现 OpenADR、S2 或 Home Assistant 控制协议。
