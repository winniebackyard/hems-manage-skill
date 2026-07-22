# 数据来源

## 内置基线

初始目录是面向类别筛查的宽泛工程范围，来源标记为 `engineering-baseline-v1`，置信度为低，不得描述成实测数据。

## 推荐实测数据集

- AMPds2：两年分钟级家庭回路数据，含电压、电流、频率、P、Q、S 和 PF。https://ampds.org/
- PLAID：多种家电及运行模式的高频电压、电流波形。https://doi.org/10.6084/m9.figshare.11733594
- COOLL：42 台家电、12 类设备的高采样率电压和电流。https://coolldataset.github.io/
- UK-DALE：长期家庭总表及家电级电力数据。https://doi.org/10.1038/sdata.2015.7
- ENERGY STAR Product Finder：认证产品和年耗电数据，不含无功功率。https://www.energystar.gov/productfinder/

## 置信度

- `high`：准确型号规格，或有样本数和测量方法的代表性实测档案。
- `medium`：地区、型号或运行模式覆盖有限的类别实测档案。
- `low`：宽泛工程估计、派生范围或弱匹配类别。

每条导入记录都要保存原始来源和转换方法，不得把数据集未发布的派生值归因给该数据集。实测档案必须记录正整数 `sample_count`；工程估算没有统计样本时使用 `null`，不得编造样本数。
