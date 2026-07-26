# 光伏与负载预测

Skill 包含可直接运行的光伏和家庭负载模型，以及完整的光伏训练程序。负载侧保留模型来源程序，但不包含完整的重新训练链路。

## 运行环境

建议使用 Python 3.12 独立环境：

```bash
python -m venv .venv-forecast
.venv-forecast/Scripts/python -m pip install -r scripts/forecasting/requirements.txt
```

模型包位于 `assets/models/`。运行时校验后解压到系统临时目录，可通过 `HEMS_MODEL_CACHE` 或 `--cache-dir` 修改。内置模型固定 SHA-256；外部模型必须同时提供 `--model-bundle` 和 `--model-sha256`。不得加载未验证的 pickle 兼容文件。

## 输入要求

- `history` 必须正好包含 168 个连续整点记录。
- `future` 必须包含紧随历史之后的 24 个连续整点记录。
- 光伏需要历史 `pv`、`srad` 以及未来 `srad`。
- 负载需要历史 `load`。
- 单位必须与训练一致：负载 kW，光伏 W。
- 内置负载模型训练配置为 `include_weather=false`，因此运行时会清零天气输入；需要天气特征必须重新训练。

```bash
python scripts/forecasting/forecast.py pv --input request.json --output pv-result.json
python scripts/forecasting/forecast.py load --input request.json --output load-result.json
```

需要把负载分位数和光伏点预测用于多情景调度时，不要手工换算单位或拼接时间轴。按 `references/robust-planning.md` 运行 `scripts/planning/build_request.py`，再运行 `scripts/planning/robust_plan.py`。

成功结果包含结构版本、模型包 SHA-256、单位、警告和 24 个预测点。光伏夜间辐照为零时输出强制为零，并应用训练时的斜率与锚点配置。负载输出 P10/P50/P90；若学习模型 P50 与近期历史尺度明显不符，会明确切换为 `seasonal_naive_scale_guard`，使用过去七天同小时经验分位数。

## 训练边界

- 运行时推理已自包含；安装 `scripts/forecasting/requirements.txt` 后，可直接使用内置光伏和负载模型。
- `pv_predict.py` 是原始 TensorFlow 光伏训练程序，训练依赖见 `scripts/forecasting/requirements-training.txt`。
- `load_predict.py` 仅保留为负载模型来源记录。原始训练依赖的 `feature_engineering.py` 和 `user_profile.py` 未提供，重新训练前必须补齐或替换这些实现。

训练可能消耗大量 CPU、内存和磁盘。预测对缺失值、单位、时区和分布漂移敏感。光伏预测必须使用可信辐照预测；用于自动化或财务决策前，必须用站点留出数据验证。
