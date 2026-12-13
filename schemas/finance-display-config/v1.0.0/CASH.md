# 原现金范围与调整后适用性

本契约服务五步流程的步骤1、2。原付款方向、实际期间、包含及CFO扣除事实保存于 `mapping.cash_scopes`；在实际批准调整后这些关系是否仍适用，保存于 `normalization.cash_assessments`。两者只引用既有绑定和自身目标，不存金额、系数、公式、完整计算图、应用回执或财务通过标记。DR-08金额/已核部分由 `generate` 调用的 `numeric_cash` 消费，不用旧损益或旧plan入口旁算。

`configuration save/read-pair`沿既有同锁CAS维护。在现有两份公司配置中按 ID 合并，仅复核受影响的映射和判断，保留其余条目。导出是可删除的检查底稿，不能成为永久事实真源。

## mapping.cash_scopes

每个ID描述同实际期间、集团及列报用途下的一组原现金对象。下面是结构示意，须用真实已核binding/身份/依据替换；不是可用于公司的数值输入：

```json
{
  "cash_scopes": {
    "cash_q1": {
      "cfo": {"binding_id": "cfo_q1", "identity_sha256": "实际64位SHA"},
      "payments": {
        "capital": {
          "source": {"binding_id": "capital_payments_q1", "identity_sha256": "实际64位SHA"},
          "role": "company_capex", "direction": "outflow_positive",
          "basis": "原资本付款以支出正方向披露，冲回保留负号"
        }
      },
      "coverage": {
        "company_capex": {"status": "complete", "basis": "已核公司资本付款原对象"},
        "intangible": {"status": "unassessed", "basis": "未含无形采购付款的金额或包含仍未核"},
        "lease": {"status": "not_identified", "basis": "未识别本组额外租赁付款；不由准则年份造缺口"}
      },
      "payment_relations": {}, "lease_cfo": {},
      "basis": "实际对象、范围及原列报依据", "evidence_bindings": ["cfo_q1", "capital_payments_q1"]
    }
  }
}
```

- 绑定引用使用公共 `configuration.binding_identity(mapping, binding_id)`，不私编码SHA。所有金额来源都是既有Reported绑定；原文破折号和未选绑定也可被引用，导出分别保留 `reported_non_numeric`、`binding_unresolved`，不补零或冒称最终missing。
- CFO锚点定义为 `cfo`，保留原分类。各来源必须为同真实起止的money流量和已知同币种；半年本金不能冒作季度。保留每项 `scope/attribution/measurement/variant`，同日期、币种或同金额不证明经济范围一致，组合依据由执行者核定在 `basis`。
- `payments`局部ID只标识实际付款对象；`role`为 `company_capex/intangible/lease`。当前公共定义资格见 `cash_facts.PAYMENT_DEFINITIONS`：公司资本付款及PPE/土地实际采购、无形实际采购、租赁本金/未拆租赁负债实际付款/实际付息（付息归租赁范围另核）。权责资本增加、损益费用、票据融资偿付不是Capex付款。其他实际现金经济对象确有必要时报告最小公共定义/角色差额，不伪装company对象绕过。
- `direction=outflow_positive`表示原值为正支出/负冲回；`cash_contribution`表示原现金表流入为正、流出为负；`unassessed`保留待核。它不等于损益 `expense_positive`，不能用abs或按当期正负猜方向。此处不进行转换。
- `coverage`每个角色分别是 `complete/partial/unassessed`；仅lease另有 `not_identified`。complete的依据须说明真实已覆盖范围，包括已含于公司资本付款的部分；不能仅因某行没找着就确认完整或零。已识别租赁付款必须列其实际对象和扣除范围/未知，不能同时声称not_identified。未识别额外租赁不增加全面不存在证明或分类桥门槛。
- `payment_relations`按唯一ID记录 `left/right`付款ID、`kind=disjoint/includes/overlap/unknown`及basis；includes是left完整包含right，不能与已含明细重复计入。程序按已声明的完整包含关系传递范围，继承已核容器的互斥关系。两个互斥容器不能共享同一已含分量，派生互斥不能与已声明包含/部分重叠冲突；矛盾在保存时拒绝。未核仍不得声称完整互斥。
- overlap表示已知部分重叠。有合法共同分量来源时增加 `portion={source:绑定引用,direction:上述方向,basis:依据}`；没有来源也可保存，导出 `overlap_amount_unresolved`。不得手填金额或用父金额差分创造原来源。给出来源时必须同期间、同币种，不能把两个整体之一充当部分；不得把同Raw复制成多项付款。
- `lease_cfo`以本组lease付款ID索引，包含 `extent=full/partial/none/unknown`与basis。full指该实际付款全已在原CFO扣除，none指已核未在CFO扣除，不是未识别就默认none。partial可给相同结构的portion，缺量化来源继续保留已知部分扣除事实。这里尚未生成FCF加回额；实际金额编译必须同时核该租赁付款确已纳入对应Capex。
- evidence_bindings可引用实际依据绑定；依据可能来自附注或其他期间的上下文，但金额来源本身严格同期间。关系basis须说明原对象和具体范围，不以通用模板代替财核。

## normalization.cash_assessments

每个cash scope至多一份当期Normalize适用性：

```json
{
  "cash_assessments": {
    "normalized_cash_q1": {
      "cash_scope_id": "cash_q1", "scope_identity_sha256": "公共cash_facts.scope_identity生成",
      "targets": {
        "cfo_q1": {"target_id": "normalize_cfo_q1", "identity_sha256": "公共configuration.digest(target)生成"},
        "capital_payments_q1": {"target_id": "normalize_capital_q1", "identity_sha256": "公共configuration.digest(target)生成"}
      },
      "state": "ready", "treatment": "inherit_reported",
      "basis": "已核实际批准处理后原现金范围及扣除关系仍适用",
      "evidence_bindings": ["cfo_q1", "capital_payments_q1"],
      "evidence_identity_sha256": "公共cash_facts.evidence_identity生成", "judgment_ids": []
    }
  }
}
```

- scope身份用 `cash_facts.scope_identity(mapping, scope_id)`；该身份同时包含原范围依据绑定的当前身份。assessment自己的证据身份用 `cash_facts.evidence_identity(mapping, assessment['evidence_bindings'])` 保存至 `evidence_identity_sha256`；只作证据而不作金额输入的绑定变化也使旧结论失效，核验时只检查证据身份。target身份用既有 `configuration.digest(normalization['targets'][target_id])`。配置层不调用金额池或 `compile_targets`，不复制正式金额/方向或应用状态。
- targets按实际绑定ID引用对应自身target，包括已使用共同分量。ready必须覆盖本适用范围全部来源，且target配置已ready。已核 `no_target_judgments`不被强加至少一条判断，但不因此承诺Normalized数值可用；后续金额层仍核实际合法路径/冻结返回。target未核、缺target可保存pending，不从自身coverage_gap断言最终Normalized不可算。
- inherit_reported是执行者对实际批准处理的范围核定，不因金额相同或Reported已有重叠就自动继承。即使继承，原范围的partial/unknown条件也保留。
- treatment=changed时需 `changes`，完整列出替换的 `coverage/payment_relations/lease_cfo`事实集合；付款成员仍是原cash scope中的对象。只替换这些事实，不更改原Reported事实或原金额。给出对应实际selected正式 `judgment_ids`，必须属于所列targets；未批准变化不能借此创造研究取舍。新portion可引用已有同期间绑定，必须包含对应目标引用。改变原对象或选源应先维护mapping。
- 目标spec或scope/来源/范围证据身份变化，旧assessment失效。合法增减付款成员时，旧ready assessment的来源覆盖资格不会先阻挡mapping保存；先报stale，再由执行者核定新范围并更新第二配置。mapping可先CAS保存并在 `stale_cash_assessments`报告待更新ID；修复第二份配置前，read-pair拒绝旧身份。正常单文件CAS不伪装成联合保存。删除仍被assessment引用的scope/来源/target先解除引用；不静默抹去已核事实。

## 公共导出与后续

```sh
.venv/bin/python -m src.finance_display.cash_facts \
  --config-dir /ABS/PROJECT/config/finance_display --data-root /ABS/PROJECT/data \
  --company TEST --scope-id cash_q1 --scope-id cash_q2
```

使用项目根Python；独立worktree使用其绝对路径。只请求本批必要真实scope IDs，不默认扫描全部范围。`compile_facts(pair, scope_ids)`提供相同公共接口。输出Reported与Normalized各自事实、原来源身份、具体条件及 `financial_review=not_certified/calculation=not_executed`。fact_set_complete仅表示当前表达/引用条件齐备，不证明金额可计算、重叠量化正确或财核通过；多方重叠等后续金额约束仍由公共编译核定。既有partial、原文及待核不转成零或最终缺值。

以当前发布身份和两份配置指纹核定本次实际输入，保留历史审核对应的原版本。

本入口导出现金事实。执行者核对并保存必要事实及配置，再按下文公共数值入口计算 DR-08。期间恢复、窗口及同比资格按对应[财务衍生计算规则](../../../handbook/财务衍生计算规则.md)分别核定。

`lease_liability_payments_cash`可作为lease实际付款来源，不代表纯本金或全部租金实付；同笔已拆本金/利息仍须包含去重。`media_content_payments_cash`忠实保留原媒体付款，可作evidence，但未核资产采购资格时不进入付款角色；coverage与原CFO/公司Capex包含仍保留实际未决。这些原对象的注册本身不提供期间恢复或金融资格，数值处理须沿下述公共现金入口。

## 现金期间来源

`cfo`及各payment/portion.source除旧binding引用外，支持两种有限期间角色。叶均为原binding引用，不允许递归来源、数值、系数、自定义公式或虚构累计/季度Raw：

```json
{"kind":"remainder","period":{"kind":"quarter","fiscal_year":2026,"slot":2,"label":"2026Q2","start":"2026-04-01","end":"2026-06-30"},"whole":{"binding_id":"真实H1","identity_sha256":"真实SHA"},"independent":[{"binding_id":"真实Q1","identity_sha256":"真实SHA"}],"direction":"cash_contribution","basis":"实际同对象/列报/原符号，累计整体与独立Q1及目标恰好无重叠覆盖"}
```

`kind=parts`则用`parts:[原binding引用…]`代whole/independent，同时声明`coverage=complete/partial`。目标period保留实际半年等；Q2单一已核部分可以归入H1 partial，不能改Q2原记录日期。complete必须恰好覆盖目标，partial必须真实有缺段；有合格同对象同期间直接数值绑定时优先直接。原文、未选及未读状态仍分别保留。

来源必须同经济定义、scope/attribution/measurement/币种/variant，真实日历不重叠。期间source增加`direction=cash_contribution/outflow_positive`声明所有叶具有同一原方向含义，须与外层付款方向一致；不能混正付款和负现金贡献先加减。CFO必须cash_contribution。原label/日期/记录/回执不改，转换和期间数值由公共程序生成。

同一assessment的targets展开到全部真实叶binding，不能制造派生目标或移挂判断。凡实际期间来源，另填`period_qualifications`，按`cfo`、`payment:<局部ID>`、`overlap:<关系ID>`、`cfo_overlap:<租赁ID>`索引，值为`{state:ready|pending,basis:实际事项与期间归属依据,judgment_ids:[全部所用叶target的selected正式判断ID]}`。原直接源不添加资格，空正式集合仍真实空；不等于零调整。此字段只核现金对象/事项归属，不存金额。

Normalized remainder运行逐冻结回执核已核集合；adjusting partial/unavailable不能机械用全年已知减前期部分已知，返回`period_adjustment_attribution_pending`，不能把未知分配给目标。retained/retain_gap、完整量化及实际零沿已核归属继续，原限制不消失。独立parts和直接季度已有合法贡献可继续，保留各期partial/unavailable限制；本门控不用于全局判断Normalized缺失。更复杂逐事项恢复如有真实必要证据，另按公共期间事项契约接续。

## 公共数值入口

`src.finance_display.generate` 按请求范围调用 `numeric_cash`，消费本次读取及自身调整结果，一次产出两版CFO、Capex、租赁重叠额、FCF。程序不read或Normalize，不消费旧plan。范围未齐按角色保留具体条件及真实known_part，非上下界；空集合不造可核零。

完整包含只计外层，互斥相加，已量化两项部分交集扣原共同来源；多重交叉不足保留条件。已核部分按完整外层、公司资本付款优先及稳定ID选择能证明不重复的组成，未被纳入的对象仍列未决；不是最大/最小估计。租赁加回只限同份Capex已纳入且实际扣CFO的交集，未纳入已核小计不能加回。Normalized cash assessment关系pending不阻合法独立CFO；其付款之间未核关系不沿Reported自动合并。

整期共同分量只在两付款当前均完整时参与扣除；仅有部分期间付款时，不能拿未分配的整期交集减少该已核部分。租赁CFO交集也须落在本次Capex实际完整纳入的付款范围。空lease集合的coverage=complete不证明重叠为零，保留`cfo_lease_membership_unresolved`；未识别额外付款及已列付款均明确未扣CFO的实际事实仍可支持零。

现金结果保留逐原来源及真实期间的有符号贡献，摘要与净额分别核验；相互抵消的已应用金额仍列出，不能将净额零显示为未作调整。原回执不修改。公共程序依次计算和汇总；汇总时缺少预期单元格标为 `not_executed`。计算异常中断时按实际落盘检查已完成步骤，保留错误并从受影响处接续，不能假定存在失败结果池或可复用草稿。

执行者按[生成与审核说明](../../../src/finance_display/README.md)核查结果、引用及金额桥；草稿的 `financial_review=not_certified` 不代表财审通过。完整 Normalized 桥不齐时保留未决条件，不补差冒充正式影响。

普通 FCF 窗口或同比需补充核定时，在对应版本配置的可选 `fcf_comparisons` 保存精确的实际现金范围组及结论。Reported 成员绑定 `scope_identity`，Normalized 成员另绑定该期现金适用性（`fcf_comparison.member_identity`）。`state` 和 `basis` 针对最终现金流，注明两端扣款及分类差异是否消除。指定 `common_payments` 时仅授权列明的共同付款小计；完整现金和不同列报、成员集合、付款组合单独核。该配置不保存公式或金额。
