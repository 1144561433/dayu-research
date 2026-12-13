# 财务展示：最小五步链路

完整展示使用两份公司配置，纯 Reported 精简请求允许只有映射配置。配置引用已发布 `data/`。程序一次读取、一次应用已批准判断，按固定公式生成同一张具名结果表。经实际财务审核后保存一份 current，HTML只读取 current。没有历史池汇集、生产者兼容层或读回重算。

对可直接承接原披露的基础金额，有适用的已批准调整才Normalize；没有时直接复用 Reported 值和来源，禁止为此补造保留判断、空回执或覆盖缺口。研究净利润及其他固定派生结果仍按[衍生计算规则](../../handbook/财务衍生计算规则.md)计算。已有具体调整的金额／期间／范围未决仍保留；纯保留资格恢复不再作为原值可用门槛。

## 入口

使用项目根 `.venv/bin/python`；从实际代码所在目录调用，`--project`明确正式数据及配置所在项目。

```sh
.venv/bin/python -m src.finance_display generate \
  --project /绝对项目目录 --company 00700 --cutoff 2026-11-25 \
  --first 2016Q1 --last 2026Q3 \
  --review records/reviews/任务/generation_review.json \
  --draft orch/workpapers/任务/candidate.json
```

`--timezone` 指定截止日的 IANA 时区，缺省 `Asia/Shanghai`。

`--verify-only`仅核本次适用配置及正式引用。生成结果始终标为未财审；程序的算术检查不代替范围、口径、原表勾稽和缺口核查。按已核公司财历识别季度或半年频率和实际起止，年度及 53 周财年依实际日期核定。期间恢复保留派生身份。

完成实际请求范围的真实财务审核及覆盖核验后，用[当前结果契约](CURRENT.md)中的审查对象保存，再生成页面；未指定精简请求时仍核九模块覆盖：

```sh
.venv/bin/python -m src.finance_display store \
  --project /绝对项目目录 --candidate orch/workpapers/任务/candidate.json \
  --review records/reviews/任务/final_review.json

.venv/bin/python -m src.finance_display render \
  --current data/_derived/finance_display/00700/current.json \
  --sha256 保存回执中的实际SHA256 \
  --output output/finance_data/00700/index.html
```

本例使用腾讯任务指定的证券代码目录。载体位置遵循本次请求；格式样例可单独指定。

已有 current 时，store 另传 `--expected-current <本轮核定保存范围时已记录的SHA256>`，防止覆盖其它任务的更新。保存前核当前配置和正式发布；任何必要审查未通过均拒绝保存。渲染不执行金融公式，完成后仍需实际浏览器、窄屏、展开及导出验收。

## 按指标请求

执行展示任务、按授权维护 current 或交付相应载体，且只需少量财务指标时，在上述 `generate` 命令增加 `--request /绝对路径/request.json`，按[指标范围请求](../../schemas/finance-display-request/v1.0.0/README.md)列明指标、Reported／Normalized 及期间视图。不传 `--first` 时仅输出最近一期，纯时点请求只使用 `--cutoff`。计算仍读取必要历史及显式关系，不生成无关的九模块或长期 CAGR。研究任务只需读取和计算时，按[正式读取接口](READING.md)返回研究底稿，不进入本节的 current 维护与载体交付流程。

Portfolio 的六项金额可分别请求 `revenue`、`gross_profit`、`operating_profit`、`parent_net_income`、`cfo`、`fcf` 的 Normalized `ltm/ltm_yoy`；五项比率请求 `gross_margin`、`operating_margin`、`parent_net_margin`、`cfo_margin`、`fcf_margin` 的 Normalized `ltm`。股数另请求已映射时点 `shares_outstanding` 的 Reported `point`。这些 ID 需要逐公司配置核定，接口存在不代表已有公司配置或数值。

精简候选走相同审核、`store`、`render` 入口；已有 current 时，生成阶段先合并同输入身份下未改变的覆盖，再提交新候选审核。保存不能丢失原覆盖。输入身份变化或共享节点冲突时明确拒绝自动增补；已有精简范围可用 `--rebuild-current` 完整重算并重新审核。处理方式见 [current 契约](CURRENT.md#精简范围与增补)。

## 载体范围

`render` 默认交付本次请求的指标、视图和期间，保留复算与追溯所需输入。完整展示按确认的模块交付，可重复传 `--module 模块名` 选取已存模块的全部期间。明确交付全部留存范围时才用 `--all-saved`。两种选项互斥，均不改 current。验收时核对 HTML 内含的范围，页面筛选仅影响浏览。

## 格式维护与验收

格式参考、职责归属和验收按[展示协议第五步](../../handbook/财务数据展示.md)执行。用户指定参考时先实际查看，记录本次采纳的布局和交互；未指定时直接复用本公共模板。

`page.py`负责将已保存结果装入页面，`worksheet.html`负责布局和交互。通用格式修正改这两个公共文件中的实际责任处，再执行上述`render`；不要只补输出HTML，不将参考文件的金额、公司事实或旧审核状态带入新结果。纯格式修改只执行渲染与验收，保持财务 schema、公司配置和已审核结果不变。

按实际变更范围验收桌面、窄屏、导航、期间视图、单位／说明展开及图表导出；特别检查“全部期间”的最早和最新列可达、表格自身滚动条静止后可见且可拖动／键盘操作，不另设位置滑块或方向按钮。将参考对照和实际截图／交互结果记入同一份载体验收记录，核current未变、受验HTML与交付文件一致。完整要求以协议为准，不另建一套模板审核或财务计算流程。

## 实现边界

- `configuration`：配置schema、正式引用及锁内CAS；复核/维护后长期复用。
- `reader`、`numeric_composition`、`numeric_period`、`numeric_cash`：复用正式读取、已批准判断和有范围约束的组成规则。
- `worksheet`、`fixed_table`、`windows`及小型指标模块：固定Decimal公式，共享原始/派生引用；没有公司私有金额或HTML公式。
- `audit`、`bridges`：实际输入、运算和勾稽检查，保留例外及限制；不自动宣告财审通过。
- `current`、`page`：受控保存、线性引用校验及离线显示。current是唯一当前结果，不依赖可删除的orch文件。

原 `assemble/prepare`、历史运行包和旧v1结果不再作为本链路入口；不作兼容迁移。尚未完成的公司事实与程序能力分别列明，不能把代码缺口记作公司未披露。

生成时按公司已核披露财历指定起止（如 2024H1—2025H2）。经确认的公司自报实际 FCF 和递延收入观察分别用 `--company-fcf <流量指标ID>`、`--deferred-revenue <余额指标ID>`，请求随 current 保存。金额默认单位和原始表列资料见 [当前结果契约](CURRENT.md)。

## 衍生规则回归

按[规则验证场景](../../handbook/财务衍生计算规则.md#规则到验证的对应)检查以下模块的断言，未覆盖的反例单独验证。项目根运行 `.venv/bin/python -m unittest discover -s src/finance_display/tests -t .`。

| 规则 | tests/ 下的入口 |
| --- | --- |
| DR-01／04 | `test_fixed_table` |
| DR-02／03 | `test_fiscal_calendar`、`test_minimal_windows` |
| DR-05 | `test_normalize_passthrough`、`test_minimal_bridges` |
| DR-06／07／12 | `test_financial_scope`、`test_fixed_table`、`test_fiscal_calendar` |
| DR-08／09／17 | `test_financial_scope`、`test_minimal_cash_variant`、`test_fcf_comparison` |
| DR-10 | `test_financial_scope`、`test_date_contracts` |
| DR-11／13 | `test_financial_scope` |
| DR-14／15 | `test_minimal_windows`、`test_operation_scope` |
| DR-16／18 | `test_fiscal_calendar`、`test_statement_units`、`test_review_boundaries` |
