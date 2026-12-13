"""Choose one monetary scale per currency; keep nonmonetary units separate."""
from decimal import Decimal
from functools import lru_cache
from .model import decimal

PREFIX = {Decimal('1'):'',Decimal('1000'):'千',Decimal('10000'):'万',
          Decimal('1000000'):'百万',Decimal('100000000'):'亿',Decimal('1000000000'):'十亿',Decimal('1000000000000'):'万亿'}

def numeric_scale(value):
    """Only an explicit numeric scale can determine a presentation unit."""
    try:
        scale = decimal(value)
    except ValueError:
        return None
    return scale if scale > 0 else None


def assign(table, pages, money_scale=None, statement_units=None):
    statement_units = statement_units or {}
    override = Decimal(money_scale) if money_scale is not None else None
    if override is not None and (not override.is_finite() or override <= 0):
        raise ValueError('指定显示倍率须为正有限数')

    @lru_cache(None)
    def lineage(ref):
        cell = table.cells[ref]
        result = {}
        def merge(other):
            for key, scale in other.items():
                result[key] = max(result.get(key,scale),scale)
        for eid in cell.get('sources', []):
            source = table.evidence[eid]
            context = source.get('context') or {}
            scale = numeric_scale(context.get('scale'))
            if scale is None or not source.get('record_id'):
                continue
            unit, currency = cell['unit'], context.get('currency')
            if currency and unit=='money' and cell.get('currency')==currency:
                merge({('money',currency):scale})
            elif unit in ('shares','number') and not currency:
                merge({(unit,None):scale})
        refs = [v if isinstance(v,str) else v.get('reference')
                for v in (cell.get('calculation') or {}).get('operands',[])]
        refs.append((cell.get('available') or {}).get('metric'))
        for child in refs:
            if child in table.cells:
                merge(lineage(child))
        return result

    for rows in pages.values():
        for row in rows:
            formats={}
            for view,refs in row['values'].items():
                if not refs:continue
                scales={};cells=[table.cells[r] for r in refs.values()]
                for ref in refs.values():
                    for key,scale in lineage(ref).items():
                        scales[key]=max(scale,scales.get(key,scale))
                amounts={currency:str(override or item['scale'] or 1) for currency,item in statement_units.items()}
                for kind,ccy in scales:
                    if kind=='money':amounts.setdefault(ccy,str(override or 1))
                shares=str(scales.get(('shares',None),1))
                unit=next((c['unit'] for c in cells if c['value'] is not None),cells[0]['unit'])
                currency=next((c['currency'] for c in cells if c['value'] is not None and c.get('currency')),None) or next((c['currency'] for c in cells if c.get('currency')),None)
                if unit in ('money','per_share') and any(c['value'] is not None and c.get('currency') not in (None,currency) for c in cells):
                    raise ValueError('同一金额序列跨币种：'+row['id'])
                scale='1'
                if unit=='money':
                    scale=amounts.get(currency,str(override or 1))
                    amounts[currency or '']=scale
                    label=PREFIX.get(Decimal(scale),'×'+scale+' ')+({'CNY':'元人民币'}.get(currency,currency or '货币单位待核'))
                    if override is None and not statement_units.get(currency,{}).get('scale'):
                        label+='（主表列报单位待核，按元显示）'
                elif unit=='shares':
                    scale=shares;label=PREFIX.get(Decimal(scale),'×'+scale+' ')+'股'
                elif unit=='number':
                    scale=str(scales.get(('number',None),1))
                    # The metric label retains the unit of observation (accounts, subscriptions, etc.).
                    label=PREFIX.get(Decimal(scale),'×'+scale+' ') or '个'
                else:
                    label={'ratio':'%','per_share':('元' if currency=='CNY' else currency or '货币单位')+'/股','days':'天'}.get(unit,row['unit_label'])
                formats[view]=dict(scale=scale,unit_label=label,money_scales=amounts,share_scale=shares,number_scale=str(scales.get(('number',None),1)))
            row['view_formats']=formats
            default=formats.get('period') or formats.get('native') or next(iter(formats.values()),None)
            if default:row.update(scale=default['scale'],unit_label=default['unit_label'])
