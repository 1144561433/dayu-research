# 损益期间适用事实

本接口补充步骤2的公司事实，沿 [DR-02／05](../../../handbook/财务衍生计算规则.md)核定。保存于既有 `<公司>.normalization.json` 的可选根集合 `period_applications`，不新增公司配置文件，不保存金额、公式、权重、回执或计算结果。

现有公共 `generate` 内的 `numeric_composition` 和 `numeric_period` 按所请求原表组成闭合必要期间事实，消费冻结 Reported 和自身 Normalize 返回，形成真实单期贡献及组成结果。`ready/fact_set_complete` 仍只表示事实资格，不能替代数值运行或财务审核。研究利润入口消费新组成结果；不另建公司公式配置。

## 目标与来源

每项引用一个既有 Normalize `target`；该目标的 mapping 仍锚定真实单季或半年 Reported 记录。累计端点只提供已有批准事项的期间依据，不改写目标 Raw、不移挂判断、不生成假季度 retain 或零调整回执。

角色按实际用途选择：

| role | 用途与资格 |
| --- | --- |
| `component` | 损益明细的期间适用性。目标自身 `judgments` 完全为空（无判断默认沿用Reported），没有已声明下层原表组成；不得覆盖已有合法本季自身判断 |
| `layer_control` | GP／OP／PBT 中的逐事项父合计控制。只承接事项，不对完整 Normalized 利润作累计差分 |
| `specific_effect` | 独立已核事项用于同季目标，如直接季度 SBC 中某个特殊部分属于 G&A。只取该事项，不把整项 SBC 或普通剩余搬入功能费用 |

允许的明细定义为 revenue、cogs、operating_expenses、selling_marketing_expense、general_administrative_expense、research_development_expense、interest_income、finance_cost、other_operating_gains_net、investment_gains_net_and_other、share_of_associates_and_jv_profit；独立事项的 direct 源另允许 sbc、investment_impairment_pnl。这两类性质披露只扩展独立事项来源，不因此成为期间恢复目标、累计端点或利润组成目标。当前接口不处理税费、税后利润归属、现金流、余额、股数或每股值。

`source` 二选一：

- `{"kind":"cumulative","whole":"整体target","parts":["独立项target"]}`：目标与各独立项按真实日期连续、无重叠、无缺日地分割累计整体。整体为 half/ytd/annual；全部同财年、同一 metric、scope、归属、币种及原始方向。默认要求实际列报变体相同；已核同经济范围但披露身份不同的情况，按下节显式核定。H1/Q2、9M/H1、FY/9M、FY/多个独立季度和 FY/H1 均以实际日期判断，不假定公历或固定天数。
- `{"kind":"direct","target_id":"独立季度target"}`：仅供 `specific_effect`。源与目标真实日期、变体、scope、归属和币种相同，指标可以不同；两端方向各用 mapping 的 `value_conventions`。来源本身必须是该真实期间，不能以累计金额代替。

所有端点是现有 Reported 绑定及其自身正式判断，不引用其他期间派生结果作为差分端点。ready 时绑定必须选定数值、币种和类型化方向，源目标均 ready；目标 pending 或 coverage_gap 带未决判断时不得绕过。没有这些条件可以保留 pending 事实，不能升格计算资格。本目标保存的期间应用均作为必要条件；同一目标仍有 pending 时不会自动选 ready 路径绕过，未选备选草稿留底稿。其它未请求子树的 pending 不扩大到当前目标。

## 累计端点的列报范围核定

`original`、`restated_disclosure` 等标识保留各记录的真实披露身份，不单独证明经济范围相同或不同。例如新列报年度和Q4原列可与同范围9M重列衔接；旧9M原列若包含不同功能项目，不能为满足字符串相同而替代。

仅累计 `source` 可以在本项增加 `presentation_alignment`：

```json
{
  "presentation_alignment": {
    "members": {
      "目标target": {"binding_id":"目标绑定", "identity_sha256":"该绑定实际64位SHA256"},
      "整体target": {"binding_id":"整体绑定", "identity_sha256":"该绑定实际64位SHA256"},
      "独立项target": {"binding_id":"独立项绑定", "identity_sha256":"该绑定实际64位SHA256"}
    },
    "basis":"已核相同功能和计量范围的具体事实、正式说明及原表定位；保留各自真实列报身份。"
  }
}
```

上例为结构说明，SHA须取公共 `configuration.binding_identity(mapping, binding_id)` 的实际结果。`members` 必须完整且仅包含本项目标、whole和全部parts，各成员与当前实际绑定一致；换源、期间、范围或列报身份变化使旧核定失效，不能只改target引用后继续套用旧核定。依据正文和成员的正式来源引用保存在配置，不仅链接可清理的任务底稿。

修改已被该核定引用的绑定时，旧核定会阻止过期映射写入。沿现有CAS/removals先撤下受影响期间应用及其必要引用（待恢复事实留本轮底稿），再更新映射、目标和重新核定的应用；每次保持可保存配置的引用闭合，不直接编辑两文件或让中间状态声称计算就绪。无绑定变化而只补核定时，仅保存第二份配置差额。

该核定只解除本项的variant相等要求。同metric及真实经济范围、币种、日期分割、方向、正式判断和逐事项归属、包含、数值控制均不豁免；未核事实不能填写ready。范围依据由执行者财审，schema通过不证明经济范围已统一，也不自动证明金额能归属目标季度。direct来源、同期间includes及其他运算不继承本项例外，不新增全局可比开关或DR-14授权。

公共事实导出和组成池保留完整核定，期间节点通过application_id引用本项；实际源Cell仍保留各自variant/basis、日期、判断及native key。未量化或尚不能归属的事项继续保留限制，不因列报核定而补零、移挂判断或差分完整Normalized利润。

## 逐事项分类与包含

`matters` 每项有 `id/scope/basis/treatment/members`。`members` 为 `[{"target_id":"端点target","judgment_ids":["正式判断ID"]}]`，只引用该端点自身真实判断。ready 时只能引用 selected 判断。

- `apply_known`：须有明确的 `effect_key`，且每个真实端点均有同事项正式已知调整。正式零仍为已知调整；partial 只承接正式已量化部分，未知剩余及限制保留。端点缺项不能推零。
- `retain`：保留正式不调整、混合剩余或未量化／不可执行事项及其限制，不生成已知贡献。按事项实际出现的端点记录，例如年度才披露且不能归属的 FX 记在年度端点。源金额已知但本次期间归属不足时，须额外填写非空 `attribution_gap`，说明实际缺少的归属事实；源正式金额和执行状态不改，不生成目标季度零贡献。retain 或下述 partial already_carried 可以带此字段；没有归属缺口时不能借保留分类跳过正式已知调整。

component／layer_control 的所有端点 selected 判断必须各分类一次，不能漏掉保留项或未知剩余。specific_effect 可以只选已核特殊部分；源目标其余判断仍在自身配置中，不纳入这个目标的事项范围。

`effect_key` 表示执行者已核的跨期经济事项身份，依据写入 scope/basis。原自身判断的 native key、Raw、正式金额／方向和回执不改；同名、同值或不同 period key 不能证明同事项或互不重叠。同一目标至多一个 ready component、一个 ready layer_control；specific_effect 同一来源不可重复，任意 ready 路径在同目标重复 canonical key 会拒绝。目标 selected 自身判断已经使用该 key 时优先直接季度控制，不另建期间应用。

layer_control／specific_effect 可在有明确 key 的 matter 中声明 `includes`：

```json
[
  {"application_id":"子期间事实ID","matter_id":"子事项ID"},
  {"target_id":"已有季度自身target","judgment_ids":["已有季度判断ID"]}
]
```

普通引用必须是同 key、同实际期间和范围的原表真实后代，沿 mapping.statement_compositions 可达；反向、无包含依据、重复及循环拒绝。ready 父项不能包含 pending 子事实。同 key 且有真实祖孙包含关系的两个期间事项不能省略控制后同时 ready：必须有该事项的显式 includes 链，由程序沿链传递至实际后代。直接季度判断仍按其自身 key 核对。此处记录父合计、已含子项及本层控制的归属依据，不生成剩余金额；有结构包含关系不证明金额足够或控制通过。

## 已承接控制和不同事项合列

两种扩展仅用于 `layer_control`，须有非空 `includes`、`effect_key`、`includes_basis`、`includes_disjoint: true` 和 `includes_coverage: complete|partial`。这些仍是实际范围事实，不填写金额。

- `treatment: already_carried`：某累计事项无法从完整端点差分，但同一真实季度已由所列独立判断或子期间事项承接。累计 `members` 仍用于原判断分类和溯源；本期控制只取实际 includes 载体的贡献，绝不以缺少判断的端点推零。complete 要有完整本期范围依据；partial 仅承接已知部分，必须带实际 `attribution_gap`，未知范围不消失。不能借此放行未核或不可用子项。
- `treatment: apply_known` 加 `includes_mode: aggregate`：父层批准合列包含多个不同 key 的独立子事项。父合列仍由实际端点回执差分；complete 必须与带符号子贡献合计精确一致，否则保持 pending。partial 保留已核父贡献减已包含子贡献的本层剩余。子事项原 key 保留，仅本层剩余使用父合列 key；不拆造正式父金额、不合并独立判断。

普通 `includes_mode` 为省略或 `same_effect`。不能嵌套重复列同一实际贡献。父层包含证明记录完整事项贡献集合；父剩余或净额为零仍可向上承接。中间层改动集合内任一贡献时，原整体证明不再有效，不能以某个叶子或同值充当整体。

数值结果的期间事项节点引用源自身 Cell 及其实际 `applied_delta`，原始回执日期/方向/native key 不改。正式零与 null 分开；partial、unavailable 和真实来源限制保留。流程警示（例如“ready 不是财审通过”）写入 basis 或任务说明，`limitations` 只记录实际财务限制。

## 独立批准组成替代合列调整

原合列调整已有完整、互斥的独立批准组成时，可复用现有 direct `specific_effect`，不新增分量金额字段或判断：

1. 映射各独立披露记录，核定各自真实期间、投资对象、功能归属、方向及币种；各来源只应用自己的正式判断，同事项重复判断仍须明确选用／排除。
2. 执行者核定独立组成完整覆盖原合列、互不重叠后，才可在原自身 target 中将该合列判断设为 `use: omitted` 并记录替代依据。原 Raw、正式判断和其他 selected 判断保持；数值相等不能代替范围证明。
3. 每个独立事项引用其源 target 和已选正式判断，以真实自身返回的 `applied_delta` 形成贡献。批准原文不能代替缺少的实际返回；来源未就绪时保持 pending。原合列 omitted 回执的 `applied_delta=null` 不等于零金额调整。
4. 父层只控制其中一个实际分量时，`includes` 指向该独立事项的 `application_id/matter_id`，其他独立贡献继续按自身范围传递。不把完整合列当单个分量，不因不同 key 而重复应用原合列及其组成。

omitted 回执保留历史判断，但其原判断限制不会自动作为当前数值限制传入。仍适用的混合剩余、归属或其他限制须沿现有 target `limitations`、已选保留判断及实际来源附注承接；已被本次事实解决的旧条件不应机械复制。此替代只改变已有批准事实的应用路径，不能据父层差分、未知剩余或同名同值新造批准。

## 保存与导出

以下是虚构片段，不能直接作真实公司事实。`income_q1` 为无自身判断的 Q1 目标，`income_h1/income_q2` 是同对象实际端点，各自完整正式不调整判断已核定。该片段用于解释旧有事实。新任务中 Q1 直接沿用 Reported。

```json
{
  "period_applications": {
    "income_q1_period": {
      "state": "ready", "target": "income_q1", "role": "component",
      "source": {"kind": "cumulative", "whole": "income_h1", "parts": ["income_q2"]},
      "matters": [{
        "id": "ordinary", "scope": "同一集团收入的普通范围", "basis": "各端点正式自身判断",
        "treatment": "retain",
        "members": [
          {"target_id": "income_h1", "judgment_ids": ["实际H1判断ID"]},
          {"target_id": "income_q2", "judgment_ids": ["实际Q2判断ID"]}
        ]
      }],
      "scope": "同一集团及原列收入", "basis": "实际来源和季度适用依据",
      "period_basis": "原表H1由真实Q1和独立Q2完整组成"
    }
  }
}
```

差额文件保留原 normalization 必填头部及 `targets/relationships` 集合；不变集合可为空，仅 upsert 实际有变化的 ID。使用 [既有 save／read-pair](README.md#入口) 的锁、CAS、正式 data-root 引用核验。删除可通过 remove 的 `period_applications` 指定 ID，引用须闭合；映射变化不能留下断裂的期间或包含关系，实际更正时同步维护受影响事实。

按明确 ID 导出本批元数据（会闭合所引用的子期间事项）：

```sh
.venv/bin/python -m src.finance_display.period_facts \
  --config-dir /ABS/PROJECT/config/finance_display --data-root /ABS/PROJECT/data \
  --company TEST --application-id income_q1_period
```

返回包含实际配置身份、所选事实、源／目标、绑定／来源、方向和判断引用。`financial_review=not_certified/calculation=not_executed` 不得改作通过。执行者核保存后的实际日期／对象／范围／判断归属及包含关系；结构和正式引用核验不能代替财务核验。

## 期间核定与复用

仅补充期间事实不改变旧审核的身份或覆盖范围。新增来源、改变绑定或更新期间判断时，按[当前展示入口](../../../src/finance_display/README.md#入口)重新生成并核查受影响的组成、研究结果和 LTM。独立读取的适用范围及证据要求见[正式读取接口](../../../src/finance_display/READING.md)。历史输入池及其回执只用于追溯，不证明当前结果已经采用新核定。
