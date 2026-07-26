# 任务级质量评估

单元测试检查局部行为，`scripts/evaluate_skill.py` 检查代表性 HEMS 工作流是否仍满足整体质量要求：

```bash
python scripts/evaluate_skill.py
```

脚本会实际执行：

1. 时序示例的数据准入、分析就绪及非破坏性滚动尖峰候选检查。
2. Home Assistant 累计 kWh 到区间平均 W 的实际转换。
3. 多情景稳健计划的逐时进出口边界、期末 SOC、计划 ID 与证书交叉检查。
4. 计划绑定动作清单的逻辑目标、人工确认、安全边界、状态证据和不可变版本链检查。
5. 新鲜正常观测应 `continue`。
6. 明显负载偏差应 `replan`。
7. 过期观测及计划内容与计划 ID 不匹配时应 `stop`。

七项标准各 0 到 2 分，总分至少 12 分，并且以下关键标准必须满分：

- `data_quality_gate`
- `cumulative_energy_ingestion`
- `robust_plan_evidence`
- `advisory_action_handoff`
- `safety_boundary`

输出版本为 `hems-skill-evaluation-v1`。`criteria[*].evidence` 保存每项可审计证据；`rubric_status: passed` 才算通过。该评估不替代真实历史数据上的预测精度评估，也不证明启发式计划为数学全局最优。

这种“代表任务 + 评分规则 + 关键项门槛”的结构借鉴了 [lenny_skills_plus](https://github.com/liqiongyu/lenny_skills_plus/tree/main/skills/energy-management) 的技能评估组织方式；评估任务和判据均针对本 HEMS 仓库独立设计。
