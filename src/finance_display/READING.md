# 正式读取接口契约

公共公式及计算条件以[财务衍生计算规则](../../handbook/财务衍生计算规则.md)为准；本文件定义接口、输入与回执。

读取请求中的 `binding` 和 `normalized` 供低层接口使用。两份公司的持久配置按[配置契约](../../schemas/finance-display-config/v1.0.0/README.md)保存，由[展示生成入口](README.md#入口)装配。

执行获授权的展示任务，已有已核公司配置而仅需特定指标时，使用[指标范围请求](../../schemas/finance-display-request/v1.0.0/README.md)通过生成、审核及 current 保存入口取得结果。研究调用使用下文的只读读取接口及[公共运算接口](PUBLIC_RULES.md)，将结果与核验依据返回本任务底稿，不承接展示 current 的覆盖、不触发其保存或展示交付。按实际任务复用公共 LTM、比率或研究利润算法。时点发行在外股数使用公共定义 `shares_outstanding`，原股份类别及真实时点随读取结果保留。

同一指标可以为金额、同比、LTM及LTM同比选择不同的正式记录组合，按 [运算输入契约](PUBLIC_RULES.md) 提供真实窗口及核定依据。每项仍调用本接口验证来源、期间、单位、截止和目标调整；不能以统一说明覆盖真实口径差异。公司原披露同比回退读取 `unit=ratio/kind=ratio`，保留原披露比率、单位及两个比较窗口。原披露为百分数时，记录原数除以 100 的换算，展示比率标为派生；已用小数比率披露的值保留来源身份；不能将项目 Normalized 结果标成公司披露。

已有命名结果的原口径标识不同，但本次实际影响已核定时，用[运算可比性评估](operation_comparability.py)单独承接结论。`Cell.notes`保存`kind=operation_comparability`及实际两端、结论、依据、证据和剩余限制；计算操作数继续引用同一结果池中的原节点，`basis`不被重写。金额未齐时不应用比较评估，不将未完成的计算标为评估通过。

按 [财务数据读取协议](../../handbook/财务数据读取.md) 核定请求、择源、转换和目标调整，使用下列接口读取 `data/` 已发布的 Raw、Normalize 及读取附注。将结果及核验依据交回调用任务；独立读取按读取协议交付。

## 请求与接口

在读取底稿记录公司、项目清单、实际期间或时点、单位币种与范围、固定信息截止日及时区，以及来源选用和转换／调整依据。逐来源核定完整正式原披露集合，逐目标形成绑定。

| 接口 | 输入与行为 |
| --- | --- |
| [PublishedCompany](reader.py)`(data_root, company, as_of, timezone, source_roles)` | `company` 为正式公司目录标识；`as_of` 为固定的 `YYYY-MM-DD`；`timezone` 为 IANA 时区。`source_roles` 覆盖公司全部 Raw 来源，逐项提供 `role=reported/excluded` 和非空 `basis`。构造时核发布集合、实际字节、主体及数据结构 |
| `reader.read(binding, expected, unit=..., currency=..., kind=...)` | 读取一个明确选定的正式记录，执行单位／股份转换及绑定中指定的已批准目标调整；返回 `Cell` |
| 组合已核读取值 | 用 [model.py](model.py) 中的 `total`、`ratio` 或 `growth` 组合已选定的输入。调用前核定实际期间、范围及可比性，保留输入引用。 |
| `reader.assert_current()` | 核对发布事务与完整文件哈希仍与创建 reader 时一致；版本变化后重读并复核受影响结果 |

`expected` 使用实际日期：期间值提供 `start/end`，时点值提供 `end`。直接读取的实际期间须匹配正式记录；累计拆分另按下文处理。月度观察值按真实月度读取，保持其实际日期和不可加总属性。

`kind` 使用 `flow`（可加总流量）、`stock`（时点值）、`shares`（时点股数）、`per_share`、`ratio`（期间比率）或 `number`（其他数量）。`unit` 使用 `money/ratio/shares/per_share/days/number`，`currency` 按实际币种提供，不适用时为 `None`。时点比率使用 `kind="stock", unit="ratio"`。执行者核对实际对象和量纲，不能用参数名称证明财务口径正确。

期间加权股数使用真实期间及 `kind="number", unit="shares"`。绑定省略`share_basis`时只做数量级转换；指定`share_basis:"unified"`时按[股份换算接口](../../schemas/reading-notes/v0.1.0/README.md#结构化股份口径)统一至`share_basis_date`或信息截止日，保留因子、事件及限制，数量级应用一次。指定`original`时保留原披露；统一受限的补充可标`share_basis_fallback:true`，不作为统一研究分母。禁止用时点参数代替期间，或将缺少已核股份说明默认为因子1。

以下 Python 调用中的变量由当前任务的已核输入提供：

```python
from src.finance_display.reader import PublishedCompany

reader = PublishedCompany(data_root, company, as_of, timezone, source_roles)
cell = reader.read(binding, expected, unit=unit, currency=currency, kind=kind)
reader.assert_current()
result = cell.as_dict()
```

接口只接受已发布集合。保存期间 pending 事务的入库验收按 [发布契约](../../schemas/publication.md) 的事务验收分支执行。

## 按列报读取

按读取任务分别核定自身列、重列比较列、适用窗口和正式记录 ID。以实际日期和来源身份调用 `PublishedCompany.read`；恢复及比较所用列可以不同，保存逐运算的选源依据。展示使用[固定配置和财历入口](README.md#入口)装配本轮输入。

## 记录绑定

| 字段 | 执行要求 |
| --- | --- |
| `record_id` | 本公司正式集合中的实际原披露记录 ID |
| `selection_basis` | 本次来源优先级、更正及范围核对后的实际选用依据 |
| `comparability` | 已核定的可比口径键；与其他输入可比的判断由执行者完成 |
| `alternatives` | 可选；已比较的其他记录及取舍、差异说明 |
| `locator` | 原文实际章节、表格或页码；保持不可得定位的真实边界 |
| `scope_basis` | 对象、父级、合并／母公司、维度及归属核对依据 |
| `scale_conversion` | 原数量级非数值或未知但实际依据已核时，提供 `reported_scale/factor/basis`；`reported_scale` 与正式字段精确一致，`factor` 为正十进制字符串 |
| `share_basis` / `share_basis_date` | `kind=shares/per_share` 默认按正式股份附注转换至截止日；日期可指定不晚于截止日的已核目标口径。明确要求原披露时设置 `share_basis="original"` |
| `share_basis_fallback` | 统一受限而另返回原披露补充值时，与 `share_basis="original"` 一起设为 `True`；保留限制，禁止把它当作已统一的比较输入 |
| `normalized` | 请求本目标的 Normalized 值时提供下节的完整判断选择和核验依据 |
| `zero_from_disclosure` | 仅用于正式否定原文足以证明本对象本期金额为零的派生路径，按下述规则提供证据 |

原数值按正式 `context.scale` 转成基础单位；百分数转成小数比率。未知数量级缺少可靠换算依据时返回不可比，禁止自动补 1。非数值数量级示例：`{"reported_scale":"millions","factor":"1000000","basis":"本表单位行已核"}`；正式字段为 null 时使用 `reported_scale: null`，另核正因子及原文依据。股份转换使用 [股份口径契约](../../schemas/reading-notes/v0.1.0/README.md#结构化股份口径)，保留原值、事件、因子和限制。

`zero_from_disclosure` 提供非空 `quote/object/basis/exceptions`，并填写 `scope_basis`。原记录须为 `verbatim`，原句逐字来自该记录，适用对象为金额流量或余额。核对完整期间、对象及例外足以证明金额为零，再返回带推导依据的派生零。未披露、未宣告、空白、破折号及“不重大”不能替代零金额事实。

工具不替执行者发现同义项目、选择最高优先级来源或核定会计性质。先检索完整正式集合并核对实际语义，再传入上述绑定。

现有 `read` 直接执行正式读取附注中的 `selection.preferred_record_ids`，保留其用户选值或勾稽裁决身份，不从 `basis` 文字重新决定采用值；当本次用户明确改选另一来源，或要求全部来源对照时，仍可能对其他记录返回 `selection_conflict`，`selection_basis` 文字不能覆盖该检查。当前接口缺少带本次授权及范围的选源覆盖／对照入口，属工程差额，不能据此认定正式金额缺失或要求改写历史用户意见。保留实际请求、冲突记录及附注，继续独立项目；展示计算只能消费满足本次选源要求且已核定的返回值，禁止删附注或手填Cell放行。独立原文对照按下文返回规则标明原始记录和接口限制，不把它冒作已通过的计算输入。

`comparability` 表达经济对象、计入范围、计量定义及可比期间，不以直接／合计取数方法或来源ID代替。不同方法已核为同一口径时复用口径键，方法依据保留在绑定和底稿；真实政策或列报变化保留原键及证据，长期运算按[展示配置](../../handbook/财务衍生计算规则.md#dr-14-全部长期指标)处理。`observation_period` 仅选择与正式记录一致的真实观察期，不能将正式 `instant` 改作区间；元数据错误交提取任务更正。经营指标的同比／环比及基期分别匹配，别名核定留在公司配置。

## 已批准目标调整

确认目标是带时刻的余额时，按已核判断的日期口径核对目标。判断时区与读取请求不同时，在 `normalized.target_period_timezone` 传入有审核依据的目标时区。来源的公开截止和显示日期继续按请求时区。目标日期口径无法核定时，交付可用的原披露并标明受限的调整。

`binding.normalized` 使用以下结构，全部 ID 和依据均来自本任务实际核定：

```json
{
  "coverage": "complete",
  "basis": "本目标全部适用判断、期间及计入关系的核对依据",
  "adjustments": [
    {"id": "adjustment_实际ID", "effect_key": "实际经济影响分量键"}
  ],
  "omitted": {"adjustment_其他实际ID": "本次不应用的实际原因"}
}
```

逐目标覆盖正式库中指向该记录的全部判断，每条列入 `adjustments` 或 `omitted` 一次。已确认保留的判断也列明实际处理；空集合须有完成覆盖核对的依据。换源时按读取协议核定事项对应，禁止将目标 ID 未命中当作无调整。

工具检查调整期间、证据公开截止、币种、方向及目标覆盖；可执行金额按正式判断应用。`partial` 只应用已核部分，`unavailable` 保持该部分原披露影响并返回限制；`adjust=false` 保持研究保留意见。`effect_key` 标识实际经济影响分量，同一影响在细项、合计及替代路径中保持一致，禁止改键绕过重复检查。

确认保留的选项参与同一事项的跨目标承接时，同样提供 `effect_key`，表示事项身份，`applied_delta` 保持 `null`。实际直接目标的 `unavailable/partial/retained` 回执约束组成中同键影响：以本目标处理为准，不再叠加该组成影响；其他事项继续应用。在实际组成计算的 `composition_reconciliation` 与 `relationship_evidence` 中回查目标判断和组成关系，按适用的金额桥核对未传递及本目标已应用的影响。累计端点回执只表示端点处理，按期间归属规则核定后使用，禁止自动套用到单季。

已核无适用判断时沿用原披露，核定依据留在底稿，不生成空回执。明确标为覆盖待核时，即使缺少 Normalize 包也保留待核状态。有应用或明确不选用的判断且处理成功时，从 `Cell.normalization_reads` 取得 `kind=normalize_read` 回执，序列化后按 `notes` 引用访问。回执执行 [读取结果 schema](../../schemas/normalize/v0.2.0/read-result.schema.json) 及金额回加校验：

| 字段 | 含义 |
| --- | --- |
| `target_record_id / period / unit / currency` | 本次原目标及真实期间；数值按基础货币或计量单位保存 |
| `base_value / result_value` | 本目标处理前后数值，十进制字符串 |
| `coverage_basis` | 本次实际适用范围与覆盖核定依据 |
| `decisions[].id / category` | 正式判断 ID 与四类已确认分类，分别保留研究方向及事实状态 |
| `treatment` | `applied` 已应用、`partial` 部分应用、`unavailable` 暂未应用、`retained` 研究保留、`omitted` 有依据的不选用 |
| `effect_key / applied_delta` | 已核经济影响分量及实际带符号应用金额；已核零金额为 `"0"`，未应用为 `null`，禁止用它推断未知影响为零 |
| `reason / limitation / source_ids` | 实际处理理由、经查仍缺的事实限制及正式判断来源；不选用记录保留选用原因，其限制不自动传入本次结果 |

四类状态和应用程度分别校验：完整合计可为 `adjust_gap + applied`；部分及暂不可执行只允许 `adjust_gap`；研究保留只允许 `retain_complete/retain_gap`。回执满足 `result_value = base_value + sum(已应用金额)`，未知部分不参与求和。重复 ID、经济影响或再次对已处理输入调用 `normalize` 均报错。证据超出截止或覆盖未完成时返回具体缺口，不生成成功处理回执。

组合计算原样保留输入目标回执作为溯源；它不是最终指标的贡献表。以最终节点的公式、操作数和实际金额桥核对传导、抵消及合计剩余影响。有独立金额桥时检查 `independent_bridge`，有期间处理时检查 `calculation.period_controls`。再由实际目标回执核回组成及方向，未形成对应证据的范围须单独核验。税效、归属或期间承接受限时保留对应限制，禁止把原目标回执中的应用金额直接累加到下游。载体读取同一已审核结果及其实际限制，不在适配层重新应用调整。

独立读取按[公共衍生指标](../../handbook/财务数据读取.md#公共衍生指标)核已选正式记录与实际期间，直接值使用上列接口；计算返回具名操作数及各自来源。展示通过 [generate](generate.py) 消费公司配置和相同规则。

## 组合处理

复用 [model.py](model.py) 的 `Cell`、`decimal`、`total` 和 `missing` 保存精确值、公式、来源、实际输入、调整及限制。`total(cells, formula, weights=...)` 执行带权求和并合并证据；默认检查重复经济影响和单位币种，缺失输入保持缺失。该函数不校验期间、财务组成或可比性，调用前完成对应检查。

已算的同指标两端金额可直接调用 `model.growth(current, prior, comparability=spec)` 计算普通同比；按[运算可比性评估](operation_comparability.py)传入本次实际两端的评估，保留原命名引用、期间和口径，使用已核的两个输入。没有评估时仍执行原口径检查；此入口不替代执行者对实际对象、范围和政策影响的核定。

| 请求 | 操作与核验 |
| --- | --- |
| 可靠的直接合计 | 对该合计的实际记录调用 `read`，应用其适用判断；核对已知组成、替代层次及未分配影响 |
| 已核组成形成合计 | 按各组成实际期间调用 `read`，核清范围、符号及不重叠关系后使用 `total`；保留默认重复检查，同一影响在组成和合计间只应用一次 |
| 原披露累计拆季／拆半年 | 按[DR-02](../../handbook/财务衍生计算规则.md)核定同财年起点、相邻边界与可比性，分别 `read` 实际期间。按 `total([本期累计, 前期累计], weights=[1, -1])` 求差，设置真实目标期间，核回加 |
| Normalized 期间恢复 | 分别核定原披露及目标调整的实际归属期间，按[DR-02／05](../../handbook/财务衍生计算规则.md)恢复可加总部分，再核传导、去重及未分配差额。展示的期间恢复见 [numeric_period.py](numeric_period.py)。 |
| Normalized 累计拆分 | 先核逐事项的两个累计端点及单季归属。仅在影响差额可确定时计算；真实累计包含关系已核后，可对本次差分使用 `deduplicate=False`，保留各影响的带符号差额。金额或归属不能确定的部分，按读取协议以单季原披露基础承接其他已核调整并保留限制 |
| 必要输入不足 | 用 `missing(reason, detail, ...)` 返回具体原因及实际输入／来源；分别保留可用原披露、合计或已知部分，禁止用部分值替代完整请求值 |
| 合格时点沿用 | 按读取协议核实际原时点、目标时点、已知变化及适用边界；保留原值及真实原时点，在独立结果中标 `origin="assumption"` 和 `carry_forward` 说明，禁止改正式日期 |

组合结果用 `Cell.period` 保存输出的真实期间、`basis` 保存实际可比口径；保留各输入的原期间与完整证据。重复检查失败先核包含／替代关系；只有已核累计差分使用上述差分分支。余额、加权股数、EPS、比率及不可加总指标按读取协议的实际转换规则处理。

交付前按读取协议逐事项核对本期归属、直接调整和计算差额。工程未提供对应检查时，在本次底稿核定并登记范围及限制。

对于目标季度，先确定累计端点和扣项各自适用的已批准调整，再一次性处理季度内的组成传导与合计剩余影响。不可分配的累计调整保留为季度限制。

已核取整精度等限制适用于本次Normalized目标时，读取接口可用 `limitation_note_ids` 绑定正式附注并校验目标。展示配置在 `normalization.targets` 的 `limitations` 中写入已核限制正文，保留 `reading_limitation`。其标记传到真实依赖，Reported及无关目标不因同一来源自动带入此限制；金额与正式判断状态不变。

## 返回、复用与交付

返回 `Cell.as_dict()` 中的 `value/reason/detail`、`origin`、`period`、`formula`、`basis`、`inputs/sources`、`effects/effect_amounts` 及 `notes`；组合处理保持这些证据。`has_limitations` 由实际批注和补充值推导。序列化精确值为十进制字符串，禁止用浮点数或只交数值丢弃依据。

独立读取明确指定的原披露记录时，核对主体、实际期间、单位和截止日前已公开的依据。读取附注缺失或过期时，可从 `sources` 取该记录的 `raw` 与 `context`，按原单位返回，并随附具体缺口。需要附注才能确定的择源、转换或调整继续保留缺口。展示和计算只承接已核定的 `value`。

可用数值的 `reason` 为 `null`，事实限制随 `notes` 返回。不可用值使用具体原因；目标调整选用、包含关系或重复调整尚未处理时返回 `adjustment_pending`，属于执行缺口，禁止标为数据缺口后交付。正式 Normalize 包或适用证据确实不足使用 `normalize_gap`，仍须完成实际缺口核查。

读取结果的复用按 [读取协议的任务记录规则](../../handbook/财务数据读取.md#二-文件位置与任务记录)核对本阶段请求、正式输入、方法、规则／程序及有效状态；证据不完整时重新读取。交付前执行 `assert_current()`，复核所交版本、实际转换与限制，核验请求清单覆盖及正反向追溯。

展示入口 `generate.py` 消费本次适用公司配置中的结构化科目标识、择源依据、财历及适用范围，按当前发布事务、实际期间和固定截止一次读取。按科目独立识别候选；同一身份存在多个口径或来源待选时，保留具体记录 ID。三年税率使用已审核的税费与税前利润窗口，合并净利润的研究估算直接引用税前结果和税率。资本开支实付款、已核部分与适用频率见 [公共读取规则](PUBLIC_RULES.md)。
