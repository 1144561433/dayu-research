# 展示持久配置 v1.0.0

本契约只承接展示步骤1、2。[读取协议](../../../handbook/财务数据读取.md#展示使用的持久映射与适用性配置)定义业务职责；本目录定义机器结构。配置通过结构/引用校验不表示财务审核通过，也不表示计算就绪。配置由[生成与保存入口](../../../src/finance_display/README.md#入口)验证并消费。

- `mapping.schema.json`：`config/finance_display/<公司>.mapping.json`。
- `normalization.schema.json`：`config/finance_display/<公司>.normalization.json`。
- `common.schema.json`：共用结构，不是第三份公司配置。
- `public-definitions.json`：公共Reported经济对象及性质/量纲清单，不存公式。既有公共ID沿已命名对象复用，新增定义按经济对象扩展；`borrowings`是新增借款现金流，借款余额使用`borrowings_outstanding`，公司资本增加与实际资本付款分别定义。项目Capex/FCF及Normalized不是直接Reported定义。清单现覆盖131类对象；新增项的meaning说明经济范围，不固化任何公司的原表格式或匹配规则。流动／非流动、归属、混合组成和列报差异仍由mapping.metrics的scope/attribution/measurement区分；共享definition_id不表示这些余额可择一或已经合计。原披露基本/稀释EPS分别为ratio/per_share，不改研究使用稀释股数的规则，也不授权直接相加。

所有结构拒绝未知字段。配置不存金额、方向系数、公共公式、完整依赖图、计算结果、应用回执或财务通过标记。正式判断的金额、方向、adjust/fact_status/execution/批准状态仍在正式Normalize包内，不在适用性配置中复制一套状态。

## 映射

顶层字段：`schema_version/kind/company/publication/sources/metrics/bindings`。

- `publication.transaction_id`为本次核定的正式发布事务，不是历史基线。引用源必须在当前发布集合且通过Reported来源资格。
- `sources`按真实source_id索引，保存相对data路径、实际文件`sha256`及原件/主体`identity_sha256`。后者由公共`digest({'subject':packet['subject'],'source':packet['source']})`生成。
- `metrics`按稳定统一指标ID索引。`definition_id`引用公共清单；确属公司独有定义时使用`company.<稳定语义ID>`，明确label、meaning、scope、attribution、measurement、kind、unit及currency。kind是经济对象性质，不是数据所在页面；股数加权平均与余额分开。相同定义/范围/归属/计量不得重复造ID。公共清单不存在的通用对象应交主Agent核定扩展，不能为绕开校验伪装公司特有。
- `bindings`按稳定绑定ID索引：metric、实际period、列报variant、basis、state、selected_record_id、candidates。一个统一指标×真实日期×列报变体只有一个槽。原列与重列可分别存在，变体不是“可比/不可比”开关。
- period保存真实instant或start/end，另含kind。instant保留正式Raw的date或带时区date-time；start/end为date。不得截断timestamp重写来源时点。quarter/half带fiscal_year/slot，annual/ytd带fiscal_year；观察窗口可以独立标observation。不用来源报告年份替代财年；累计不改为季度。期间恢复不放映射。
- 每个candidate引用source_id、record_id、`record_sha256=digest(正式Raw记录)`，保存选值依据和metadata：原label（正式记录为null则原样保留）、unit、scale、currency（未知保持null）、column_role、measure_role、locator、sign_meaning。可补statement/table/parent_label/column_label；无法核定时不虚构。原始金额不复制。metadata是核验对象，不允许借此改写Raw事实。原名为空时以已有父级、行列及定位说明实际对象，不补造原名；统一指标的label仍为明确非空名称。
- column_role区分reported、company_adjusted、adjustment、component、context。measure_role独立记录该记录实际经济性质：reported_measure、company_adjusted_measure、adjustment_effect或context。直接披露的SBC损益费用可在adjustment列中仍是reported_measure，需以实际费用对象与范围为依据；不能只看列名推断金额性质。公共Reported对象只接受reported_measure；公司披露非GAAP本身可作为独立公司Raw指标，但不是项目Normalized。
- `facts`保存必要对象、包含、股份、政策等事实正文；`note_ids`引用正式附注。`relations`可记录includes/component_of/alternative/restated_variant/same_object/different_object及明确binding_ids和依据；这是事实关系，不是加减公式。

现金收付、现金流间接法调节项、权责损益及余额是不同经济对象：现金流中的折旧、SBC、公允价值或处置损益调节仍是公司直接Reported记录，不是项目Normalize应用；具体`column_role`按原列、`measure_role`按实际经济金额性质核定。含“公允价值／处置”字样不构成非现金调节资格，投资购入付款和处置收款仍按实际现金性质绑定。付款、总额收款与明确净额列报分别使用对应定义；不凭符号补造缺少的一端。通用类别中的不同投资工具、资产范围、归属和合列组成继续分开，定义注册不批准候选池的实际分组。同一记录分别承接公司资本付款汇总或具体PPE付款等用途时核包含／同对象关系，不重复计入；融资票据本金定义只用于已经核定的本金，混合结算未拆不能套用。

`investments_in_associates`不限于普通权益法投资；联营公司可赎回工具等独立原表余额可复用此定义，以不同指标的scope/measurement保留工具和计量分类。共享定义不构成同对象、包含或可比性结论，不自动把可赎回优先股与其他可赎回工具当别名，也不将独立余额择一或默认相加。

状态：`bound_numeric`、`bound_text`必须选择一个候选；`selection_pending`、`scope_pending`、`formal_unmatched`、`not_applicable`不选值并写明basis。数值绑定只表示原始记录有数，不代表单位/股份/运算资格均已核。原文破折号仍是bound_text，不自动零，不等于科目未披露。未匹配可保留已经排除的候选，说明排除原因。

仅对已核停止披露的指标，在可选的 `disclosure_lifecycle` 按 `metrics` 的 ID 填 `last_disclosed`（最后披露日）、`stopped_from`（停披起点）、`source_ids`（已绑定的正式来源）及 `basis`（定位及判断依据）。有替代或已恢复时分别填 `replacement` 和 `resumed_on`。日期按实际先后填写。只在截止日前已有相应证据时采用，缺列本身不能证明停披。恢复后的记录保留停披期间，恢复前的历史截止任务按当时可得的资料核定。

## Normalize适用性

顶层字段：`schema_version/kind/company/publication/timezone/formal_normalize/targets/relationships`。

`formal_normalize`引用本公司正式Normalize包的path/sha256；发布集合确实没有该包时为null；没有适用调整的基础调整目标沿用Reported，不虚构正式调整或保留判断。研究净利润及其他固定派生结果仍按[衍生计算规则](../../../handbook/财务衍生计算规则.md)计算。已识别但待批准／待核的具体事项另记pending，不能冒称不存在。

每个target包含：

- `mapping={binding_id,identity_sha256}`；指纹由`binding_identity(mapping,binding_id)`生成，覆盖绑定、定义、实际记录及来源身份。它不包含同源文件无关记录的变化；正式文件SHA仍单独核对。
- `state=ready/pending/coverage_gap`仅表示适用关系核定状态，非已应用或财务通过。
- `coverage=all_target_judgments/no_target_judgments/unchecked/not_published`。已就绪目标逐项列出自身全部正式判断；无自身判断用no_target_judgments、空judgments及ready，基础调整目标执行时直接复用Reported，不生成Normalize回执，不以此标coverage_gap或索取额外保留判断；派生计算仍按适用公式执行。已知具体事项的范围不足／未决另列，不能由空数组绕过。
- `layer/scope/basis`说明实际作用层级、范围及依据，`limitations`保留必要限制正文，`note_ids`引用正式附注。
- `judgments`每项引用id、target_record_id、`judgment_sha256=digest(正式判断记录)`、use及basis。`use=selected/omitted/pending`表示选用关系，不复制正式adjust结论；selected中的正式retain仍是保留，不是金额调整。选用调整须有effect_key，同一目标不能重复选用同一经济影响。待择源目标可登记其真实候选的pending判断，不能声称已适用。

timezone为明确的IANA时区；判断必须仍属于自身Raw、真实期间，不能换target_record_id移挂。对Raw timestamp，复用正式读取规则按该时区核定判断对应日，原timestamp保持不变。更换来源时，映射它实际承载的Raw，再核自身判断和层间关系；累计目标不改季度。正式partial/unavailable及retain_gap可保持关系就绪并引用原限制，程序不自动清除事实缺口，也不把未知当零。研究税率需要的Reported税费/PBT等可只在映射中出现，不强制为所有B输入建Normalize目标。

`relationships`保存targets之间的includes、component_of、alternative、same_effect、period_correspondence或already_excluded事实关系，含实际state、scope及basis，适用时带effect_key。targets有序：includes/component_of以第一个为主体、第二个为客体，period_correspondence仅表示已核实际期间对应关系；均不赋系数或改变公式。关系两端保留各自正式目标/日期；跨层承接、恢复金额及去重实际应用由后续公共规则决定。关系引用必须闭合；未核目标不能形成ready关系。

## 入口

在项目根目录使用`.venv/bin/python -m src.finance_display.configuration`；在独立工作树时使用项目根的Python绝对路径。

```sh
.venv/bin/python -m src.finance_display.configuration definitions
.venv/bin/python -m src.finance_display.configuration validate --mapping /ABS/full.mapping.json
.venv/bin/python -m src.finance_display.configuration validate --mapping /ABS/full.mapping.json --normalization /ABS/full.normalization.json --data-root /ABS/PROJECT/data
```

validate输入须为完整配置；差额由save锁内合并后验证。不带data-root仅检查结构、引用及日期；带data-root核当前正式发布、原记录/判断/来源指纹及元数据。输出`binding_identities`用于填写Normalize引用；所有指纹都使用公共helper，不手写、不用格式不同的私有JSON编码代替。

保存采用**完整头部+按ID给出的差额集合**，不复制未修改条目：

```sh
.venv/bin/python -m src.finance_display.configuration save --config-dir /ABS/PROJECT/config/finance_display --data-root /ABS/PROJECT/data --delta /ABS/mapping.delta.json --expected-sha256 absent
.venv/bin/python -m src.finance_display.configuration save --config-dir /ABS/PROJECT/config/finance_display --data-root /ABS/PROJECT/data --delta /ABS/normalization.delta.json --expected-sha256 absent
.venv/bin/python -m src.finance_display.configuration read-pair --config-dir /ABS/PROJECT/config/finance_display --company TEST --data-root /ABS/PROJECT/data
```

后续更新用目标文件最近实际读回的SHA替代`absent`。两文件共用固定`.<公司>.configs.lock`（例如`.TEST.configs.lock`），锁内重读、核CAS、合并、校验、原子替换及读回；不删除锁。旧身份失败后重新读回核差额，禁止盲重试。按 [configuration.COLLECTIONS](../../../src/finance_display/configuration.py) 所列映射与适用性集合，仅增补或替换显式给出的 ID，保留其他内容。修改某ID时提供它的完整新条目。

显式删除另用`--remove /ABS/removals.json`，例如`{"bindings":["obsolete_binding"]}`；同次不能又更新又删除同一ID，删除后仍须满足引用闭合。不支持把旧格式改名后直接覆盖。

先保存映射是合法阶段：相关变化会在回执的`stale_normalization_targets`指出旧适用性关系失效，不自动修改另一文件。修复Normalize前，成组读回会拒绝失效关系；映射可独立validate继续处理。两文件原子保存成功分别记实，不伪装成一笔联合事务。当前入口不作金融结果保存、不写Raw/Normalize/附注或发布集合。

例子位于`examples/`，全部为虚构对象，仅供结构说明；不能用于真实公司或替代实际批准。测试：

```sh
.venv/bin/python -m unittest discover -s src/finance_display/tests -t .
```

## 原表组成事实（可选；不保存公式）

已核原表符号、同列报完整组成需要供公共编译机械消费时，在 mapping 根集合增补：

```json
{
  "value_conventions": {
    "cost_q1": {"convention": "profit_contribution", "basis": "原表费用为损益负贡献，冲回保留正号", "evidence_bindings": ["cost_q1"]}
  },
  "statement_compositions": {
    "gross_q1": {
      "parent": "gross_q1", "children": ["revenue_q1", "cost_q1"],
      "coverage": "complete", "disjoint": true,
      "scope_basis": "同一集团、期间及实际列报的完整互斥组成", "basis": "实际原表位置与范围依据",
      "evidence_bindings": ["gross_q1"]
    }
  }
}
```

这是示意片段，ID必须替换为实际已有 binding。`profit_contribution` 表示原值是正收益/负扣项；`expense_positive` 表示原值是正费用/负收益（如性质研发披露）。两者都保留原负数/冲回，不按金额符号、中文名称或 `sign_meaning` 猜方向，不写系数或公式。仅适用于已选货币流量原值；方向字段不改 Raw/Cell，也不构成已计算方向节点。

原表包含事实须有真实期间、对象、币种及 scope_basis。`complete/partial` 与 `disjoint` 分别说明覆盖和是否互斥；部分、重叠、未知币种或缺方向不能作为完整加总资格。性质研发/SBC若包含在功能费用中，不得再列为完整互斥新增扣项。同经济对象或同Raw的不同变体不能重复组成；不得用金额差额填剩余项。每个父绑定只有一个事实集合，不同实际列报使用独立绑定。事实证据引用与删除仍受公共CAS合并、引用闭合校验；现有绑定身份不因增加根级事实而改变。

Normalize沿用现有 `relationships`，不新增平行关系集合。有明确父子承接事实时可补：

```json
{
  "kind": "same_effect", "targets": ["parent_target", "child_target"],
  "effect_key": "verified_effect", "state": "ready", "scope": "实际同事项范围", "basis": "正式判断及包含依据",
  "application": {
    "parent_target": "parent_target", "parent_judgment_ids": ["实际父目标判断ID"],
    "children": [{"target_id": "child_target", "judgment_ids": ["实际子目标判断ID"]}]
  }
}
```

`application` 适用于 `same_effect/includes/already_excluded/retained`。父与子精确对应原 targets；判断须属于自身实际目标，ready引用selected，pending不升格。除父 `retained` 外，所引判断的effect_key须一致；`retained` 父项可无effect_key，但须引用正式 `adjust=false` 判断，不能伪造零金额。不同实际期间或币种不能用此接口代替累计差分、税效或归属核定。无application的旧same_effect仅记录身份，不能自动传导；有application也不替代实际回执及金额核验。

按明确组成ID编译本次事实范围（递归承接其已声明子组成），不取金额、不Normalize、不写计算图：

```sh
.venv/bin/python -m src.finance_display.composition_facts --config-dir /ABS/PROJECT/config/finance_display --data-root /ABS/PROJECT/data --company TEST --composition-id gross_q1
```

返回 `fact_set_complete` 仅表示所需结构事实齐备；金额勾稽、适用性及研究公式尚未执行。关联关系包含实际外部target引用时会单列 `external_target_ids`，不自行跨层扩算。全部公司事实由执行者核定，schema通过不认证财务正确性。

application的状态沿关系本身的`state`：ready的父/各子绑定必须沿mapping中已声明的原表包含链可达（直接或祖先）。缺少包含依据时关系保留pending；不能由同key、同值或before/after标签猜方向。包含集合可为partial，不强制可靠合计补齐全部明细；其是否完整、互斥与金额勾稽仍分别核定。`already_excluded`在此表达Normalize层已承接的原Reported包含事项，不用来伪造Reported原表包含关系。

## 期间适用事实

跨期事项及父层控制保存于 normalization 可选根集合 `period_applications`，具体字段、合法端点、直接季度优先、正式零／partial／unavailable、包含控制、保存和旧池复用见 [PERIOD.md](PERIOD.md)。现有 `relationships.application` 仍只处理同期间；旧 `period_correspondence` 不自动转为执行路径。本事实接口仅核事实和引用；现有公共 `generate` 内的 `numeric_composition` 和 `numeric_period` 另消费必要事实和冻结输入，按逐事项贡献形成单期结果，仍须实际运行及财务审核。

## 现金范围事实

按[原现金范围与调整后适用性](CASH.md)在 mapping.cash_scopes 保存实际付款方向/包含/CFO扣除，normalization.cash_assessments引用实际目标核调整后范围。公共cash_facts只校验和导出事实，允许已知部分重叠但量化源未知；不计算现金金额、不新增第三配置、不把结构齐备当财审通过。新集合沿既有同锁CAS按ID合并；stale_cash_assessments逐项报告过期关系。

原现金对象补充：`media_content_payments_cash`保留媒体内容付款的资产/服务范围待核，只作Reported及范围证据，不直接取得无形采购/Capex角色；`lease_liability_payments_cash`保留租赁负债原实付及未拆构成，现金lease角色可引用但CFO扣除/包含仍须另核。不以纯本金、负债变动或租赁费用替代。

现金来源可登记有限 remainder/parts 真实期间角色（不存公式），Normalize现金期间资格与全部实际selected判断关联。数值DR-02/DR-08由 `generate` 调用的 `numeric_cash` 消费，详见[CASH契约](CASH.md#现金期间来源)。原cash_facts仍只导出事实，不代金额或财核。


### 功能营业费用的独立覆盖范围

`statement_compositions[ID]` 可选 `functional_expenses`，仅用于实际 OP 父层：

```json
"functional_expenses": {
  "children": ["actual_selling", "actual_administration"],
  "coverage": "complete",
  "basis": "本期间原表功能费用全范围及证据核定；性质研发/SBC已含在内",
  "evidence_bindings": ["actual_op", "actual_selling", "actual_administration"]
}
```

children 必须非空且恰为该 OP 已声明直接行中全部公共功能费用角色（营业费用总项/销售/行政/独立功能研发）；不能选择性删行、塞性质项目或填公式。coverage=complete/partial 只陈述这些行对完整功能营业费用的覆盖，不改变整体OP的coverage。basis/evidence须由执行者核定，不能因两个金额存在推完整；证据删除或原功能行集合变化未同步将拒绝保存。原disjoint/已声明包含关系仍有效，不授权重复相加。

没有此字段时保持原规则；整体OP partial但费用子范围complete时，公共Reported费用率可只消费费用和收入，缺Other/利息不成为费用金额前置。显式子范围partial不能被整体complete放行。该信息是公司原表范围事实，保存于mapping，不写到Normalize判断或task公式。更新组成条目须按既有CAS提交完整条目并read-pair；不为本字段伪造营业费用Raw/metric。


### Reported期间口径组

可选mapping.period_comparability按ID保存已核端点的可比性，公司执行者核定后用既有CAS合并/read-pair。它只回答“这些正式端点属于同一可加总对象/范围/列报”，公共算法另生成目标与运算；不保存whole/prior/target角色、公式、权重、金额、读取/应用状态或私有依赖图。

```json
"period_comparability": {
  "actual_rd_same_year": {
    "members": [
      {"binding_id": "actual_rd_fy", "identity_sha256": "<当前binding_identity>"},
      {"binding_id": "actual_rd_9m", "identity_sha256": "<当前binding_identity>"}
    ],
    "state": "comparable",
    "basis": "已核实际对象、范围、财年与列报可比，证据在端点原文/原表",
    "evidence_bindings": [
      {"binding_id": "actual_rd_fy", "identity_sha256": "<当前binding_identity>"},
      {"binding_id": "actual_rd_9m", "identity_sha256": "<当前binding_identity>"}
    ],
    "limits": []
  }
}
```

state 取 comparable、pending 或 incomparable。成员须属于同一经济指标；累计恢复要求同财年及同列报，跨年比较与重列窗口按实际成员核定。流量期间恢复适用于币种已知、范围可加总的货币流量，包括已核定的公司自报指标。时点货币余额可登记期末比较依据。股数、每股指标和时点余额各依其规则处理。evidence_bindings非空且必须是members子集，同用当前mapping_ref指纹；本单元不接组外证据。端点身份/择源/范围变化须重新核定，不由旧comparable静默许可。组的必要成员全部进入公共读取资格（包括固定截止），不另读证据金额。limits只存真实数值/用途限制，不把“尚未计算”等流程状态当限制。

period_comparability 的 member_scope 缺省为 exact，只认可声明的成员组。只有逐成员核为相同经济范围的 comparable 事实可设 pairwise_equivalent，允许核实的成员子集复用。用途专属选列仍以完整声明为准。精确待核优先于任何大组，冲突保持待核。

本契约没有要求给每个同比/LTM保存新图，亦不推定跨政策可比。率入口只在有真实目标日期且缺直接binding时依DR-02恢复命名金额；合法直接值优先、已存在未选/原文不绕过，细节见[Reported率](../../../handbook/财务衍生计算规则.md)。Normalize跨期事项仍归period_applications，两种事实与计算职责不混。


滚动窗口在需要改变历史选列时使用 `ltm`（一个窗口）或 `ltm_yoy`（两个窗口）。`quarter_sources` 按实际日期引用直接绑定、同列报的累计整体和独立段，或已核完整组成的 ID 和指纹。没有直接合计时，`reported_breakdowns` 引用标识经济对象的正式绑定、实际组成和结算／付款范围。公共程序按 DR-04 加总互斥组成，或按公司已披露的现金桥扣已核资本付款。配置只保存事实，输出保留派生身份。研究版本的跨列报比较另核 `comparison_effects`。

公司正式比较列可在 period_comparability 中登记 usage 为 issuer_yoy 的相邻财年同一财季或同一半年的两个实际期间及依据，仅供该对期间普通同比。确需采用披露百分数时，reported_growth_binding 引用本期同对象的正式同比列。数值候选在 metadata.issuer_yoy.comparison 逐字引用原同比表头或维度值，按原披露在 sign 记录带符号值 signed 或非负幅度 increase／decrease，依据写在 sign_meaning。未核定时保留原文，不作数值回退。第二配置的 comparison_effects 绑定该组事实指纹和实际承接的已批判断，给出 aligned 或 residual_unresolved 的具体事由。单次用途事实不参与累计恢复或其它窗口。capital_components 保存同一实际期间、币种及资本角色的互斥成员和原符号，注明覆盖全部还是仅已核部分；公式由公共程序提供。

普通同比在 `period_comparability` 登记本次比较实际使用的两个同频期间。某端只能由同列报累计列恢复时，`quarter_sources` 指向累计整体和独立前段，成员涵盖全部实际绑定。Normalized 的 `comparison_effects` 可按四个连续季度、两个连续半年组成的 LTM 窗口或同比两端登记 `judgments_by_end`，程序在对应期间的实际计算输入中核实承接；结论区分已统一、剩余影响待核、已证实无法统一。现金付款作为无形资产采购时，按来源及资产性质核用途；对于媒体内容付款，将实际采购依据的绑定引用放入该付款的 `purchase_evidence`。现金流保留原值但带未量化事项时，期间资格保留其具体依据和正式判断。

现金流量中的有符号净值使用 cash_contribution；需要转为现金负贡献的原流出幅度使用 outflow_magnitude。分红、回购、收购及还本按付款规模展示，原文已按正支出披露时使用 payment_positive，保留原值；原现金流表按负贡献披露时使用 cash_contribution，由公共计算转为付款规模。方向须注明具体维度或原句，并保留退款／冲回的实际符号。余额的 period_comparability 可登记相同主体、币种、流动性和测量范围的已选时点，用于比较和端点差额；余额不参与流量的期间恢复。

DR-11 主行的 book_borrowings_notes_leases 和 book_cash_equivalents 各用 prior_year_comparison 声明本期与上年同一财期末的范围关系。group_id 指向上期同角色组成，两份 identity 均由 capital_structure.membership_identity 生成，state 和 basis 记实际核定。完整同比要求两端余额及两种范围均可比。financing_debt 和 repayable_cash 用于保守研究口径。issuer_net_debt 用于公司自报的对照，sign 统一为债务正方向。两种对照只进入详情。

ltm_yoy 的两个窗口须为同一经济对象截至相邻财年同一财期的完整十二个月。每端优先取四季，实际半年序列取两个半年。某端缺少合格组成时，恰好覆盖该端的已核同列报全年可作为备用；研究税后利润仍须具备各组成期间研究税率和税后利润。

ROIC 优先引用已核租赁口径的运营利润；否则引用同窗口的具名 Reported 运营利润。capital_components 的 roic_lease_adjustment 用带符号的实际、互不重复期间金额记录可量化的范围调整。可靠的完整 financing_debt 时点可用 retained_nonoperating_assets 的 basis 和同日 evidence_bindings 记录确已复核、暂无可量化扣除项的依据；已有非经营资产扣除金额时优先扣其已核部分。

DR-15 的 borrowed_cash 成员可以引用已核的票据发行净收款。按真实现金期间核其与借款流入是否分列，保留实收口径；principal_paid 的证据单独核定。各流量组的 coverage 只说明该实际期间。完整或部分窗口、账面 ROIC 和新增率由公共公式生成。比较两个 LTM 时，period_comparability 核实际采用的年度、累计或分期成员；已有用途选列及其限制继续生效。

时点发行在外股数使用 `shares_outstanding`（stock／shares），以公司映射的 scope、attribution、measurement 保留实际股份类别和经济权益范围。只承接明确的发行在外股数；已发行股数、库存股、股本金额和期间加权平均股数不互换。通过指标范围请求的 `reported/point` 输出时保留真实披露时点，不推断 ADS 或其他权益换算。
