# 指标范围请求 v1.0.0

这是公共财务计算入口的可选请求，不另建财务事实或结果库。`generate --request <JSON>` 验证 [schema](schema.json)，再按[生成入口](../../../src/finance_display/README.md)以本次适用的已核配置解析指标和必要依赖。省略该参数仍生成原完整展示。

```json
{
  "schema_version": "1.0.0",
  "targets": [
    {"metric": "revenue", "version": "normalized", "views": ["ltm", "ltm_yoy"]},
    {"metric": "gross_margin", "version": "normalized", "views": ["ltm"]},
    {"metric": "shares_outstanding", "version": "reported", "views": ["point"]}
  ]
}
```

`metric` 是公司映射中的稳定指标 ID，或既有公共派生指标（如 `capex`、`fcf`、`gross_margin`）。同一指标／版本只列一次；`views` 明确列出需要的结果，不含公式。支持已映射货币流量的 `period`、`ltm`、`yoy`、`ltm_yoy`；公共比率只取 `period` 或 `ltm`。Normalized 仅限现有公共公式支持的经济对象，不能借请求创建新的 Normalize 方法。调用前按公司的真实定义核对 ID，不按显示名称猜测。

时点指标使用 `reported` 和单独的 `point`；不与其他视图混用。`shares_outstanding` 的公共定义是时点发行在外股数。公司映射保留真实股份类别、权益范围、计量、时点和来源。请求不推断 ADS 比例、不扣估计库存股，也不使用期间稀释加权平均股数或股本金额兜底。

公司、固定截止及请求财期沿用生成入口参数。流量请求省略 `--first` 时只输出截至截止日最近已披露一期，仍读取 LTM、同比、研究税率等实际需要的历史输入；显式起止可请求多期。纯 `point` 请求按截止日定位，省略季度／半年财历，禁止传入 `--first/--last`。时点取截止日内最新原列绑定，排除全部候选均证实晚于截止才公开的绑定；若该绑定未选定或无值，保留具体缺因，不退回更早数值。结果列为“截至截止日”，Cell 保存实际披露时点，不能理解为实时股数。

正式发布集合及配置引用仍完整核验。数值读取、Normalize 与计算按所需范围及已声明的组成、期间、现金依赖展开；期间恢复、可比性、Normalized 税率及未知处理复用既有内核。不能以结构校验替代逐公司财务审核。

输出仍是 `finance_display_current_v2`，精简行归入“指定指标”。`request.selection` 固定本次请求，`selected_period_ends` 固定本次流量输出日期，`coverage` 枚举全部实际输出槽（指标／版本／视图／列日期）。每槽必须有具名值或具名缺因。读者按这些键取值，不依赖数组行号。金额、币种、真实期间、来源与限制从所引 Cell 读取；显示倍率不改变原数值。

首次精简结果可经真实审核保存为唯一 current。同身份增补在交审前保留原覆盖，保存端再次检查；身份变化或共享结果冲突时拒绝自动承接；已有精简覆盖可通过 `--rebuild-current` 全部重新计算及审核，仍绑定原 current SHA。完整范围与更新规则见 [current 契约](../../../src/finance_display/CURRENT.md#精简范围与增补)。
