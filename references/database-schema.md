# 数据库结构

`assets/appliance-profiles.sqlite` 由 `assets/appliance-profiles.seed.json` 生成。修改 seed 后重新构建并校验，不要直接编辑 SQLite 文件。

## 数据表

- `metadata`：结构版本和构建信息。
- `sources`：来源、URL、来源类型、许可证和备注。
- `appliance_types`：规范类型、中文名、分类、负载类型和描述。
- `aliases`：标准化的多语言查询别名。
- `operating_profiles`：按模式保存 P、Q、S、PF、启动、占空比、地区、电压、频率、样本数、置信度和来源。

所有范围必须满足 `min <= typical <= max`。功率不得为负，PF 必须在 `[0,1]`，S 不得小于 P。未测量字段使用 `null`，不能用零替代缺失证据。`sample_count` 对实测来源必须为正整数；工程估算或厂商规格没有统计样本时保留为 `null`。

```bash
python scripts/build_database.py
python scripts/validate_database.py
```
