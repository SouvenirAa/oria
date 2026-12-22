"""Reject demonstrably truncated source amounts; never invent a replacement price."""
from decimal import Decimal, InvalidOperation
import re
from uuid import UUID

PRICE_EVIDENCE_POLICY_VERSION = 'm1-source-amount-integrity-20261107-v1'
NUMBER = r'\d+(?:[.,]\d+|[ \u00a0\u202f]\d{3})*'
CURRENCY = r'(?:(?<![A-Za-z])(?:EUR|USD|CNY|RMB|GBP|AUD|CAD|HKD|JPY|TWD)(?![A-Za-z])|[€$£¥￥])'
MONEY = re.compile(rf'{CURRENCY}\s*(?P<prefix>{NUMBER})(?P<multi>万|千)?|(?P<suffix>{NUMBER})\s*{CURRENCY}',re.I)
SPLIT_EURO = re.compile(r'(?<![\d.,])(?P<whole>\d+(?:[.\u00a0\u202f]\d{3})*)€(?P<cents>\d{2})(?!\d)')


def _decimal(value):
    try:
        number=Decimal(str(value))
        return number if number.is_finite() else None
    except (ValueError,TypeError,InvalidOperation):return None


def _number(token):
    token=re.sub(r'[ \u00a0\u202f]','',token)
    if ',' in token and '.' in token:
        decimal,grouping=(',', '.') if token.rfind(',')>token.rfind('.') else ('.',',')
        whole,fraction=token.rsplit(decimal,1)
        if len(fraction) not in (1,2) or not re.fullmatch(r'\d{1,3}(?:'+re.escape(grouping)+r'\d{3})+',whole):return None
        return _decimal(whole.replace(grouping,'')+'.'+fraction)
    for separator in (',','.'):
        if separator not in token:continue
        if token.count(separator)==1 and len(token.rsplit(separator,1)[1]) in (1,2):return _decimal(token.replace(separator,'.'))
        if re.fullmatch(r'\d{1,3}(?:'+re.escape(separator)+r'\d{3})+',token):return _decimal(token.replace(separator,''))
        return None
    return _decimal(token)


def _expressions(text):
    expressions=[]
    for match in MONEY.finditer(text):
        amount=_number(match['prefix'] or match['suffix'])
        if amount is not None:expressions.append((match.start(),match.end(),amount*{'万':10000,'千':1000}.get(match['multi'],1)))
    for match in SPLIT_EURO.finditer(text):
        whole=_number(match['whole'])
        if whole is not None:expressions.append((match.start(),match.end(),whole+Decimal(match['cents'])/100))
    return expressions


def source_amount_conflicts(evidence):
    """Only a complete monetary token enclosing the adopted raw span can refute it.

    Missing source text is not manufactured evidence. Different prices elsewhere
    on the same page, or unknown/ambiguous formats, do not refute a selected token.
    """
    conflicts=[]
    def visit(node):
        if isinstance(node,list):
            for child in node:visit(child)
        elif isinstance(node,dict):
            price=node.get('monetary_evidence')
            if isinstance(price,dict):
                raw=price.get('raw');amount=_decimal(price.get('amount'))
                source=node.get('source_result') or {}
                texts=[price.get('context'),'\n'.join(str(source.get(k) or '') for k in ('title','snippet'))]
                if isinstance(raw,str) and raw and amount is not None:
                    for text in texts:
                        if not isinstance(text,str) or raw not in text:continue
                        values=[];tokens=[];invalid_roles=[]
                        for occurrence in re.finditer(re.escape(raw),text):
                            before=text[max(0,occurrence.start()-75):occurrence.start()]
                            after=text[occurrence.end():occurrence.end()+90]
                            code=re.match(r'(EUR|USD|CNY|RMB|GBP|AUD|CAD|HKD|JPY|TWD)\b',raw,re.I)
                            # Only the demonstrated French warranty phrase is
                            # conclusive; PriceEUR/PreisEUR label concatenation
                            # is not evidence that a monetary value is false.
                            embedded=bool(code and code[1].upper()=='EUR' and re.search(r'Garantie\s+construct$',before,re.I)
                                and re.match(r'\s*ans\b',after,re.I))
                            shipping=bool(re.search(r'(?:shipping(?: fee)?|delivery charge|delivery window|运费|邮费)\s*[:|]?\s*$',before,re.I)
                                or re.match(r'\s*Receive SMS with one.hour delivery window',after,re.I))
                            invalid_roles.append('currency_token_inside_word' if embedded else 'delivery_charge_not_product_price' if shipping else None)
                            full=[v for v in _expressions(text) if v[0]<=occurrence.start() and v[1]>=occurrence.end()]
                            if not full:values.append(None);continue
                            span=max(full,key=lambda v:v[1]-v[0])
                            values.append(span[2]);tokens.append(text[span[0]:span[1]])
                        # The archived local context takes priority. Repeated raw
                        # tokens with different enclosing prices cannot establish
                        # which occurrence was adopted without an exact locator.
                        if invalid_roles and all(invalid_roles) and len(set(invalid_roles))==1:
                            conflict={'reason':invalid_roles[0],'raw':raw,'adopted_native_amount':str(amount)}
                            if conflict not in conflicts:conflicts.append(conflict)
                        elif values and None not in values and len(set(values))==1 and values[0]!=amount:
                            conflict={'reason':'source_amount_token_conflict','raw':raw,'adopted_native_amount':str(amount),
                                'complete_source_token':tokens[0],'complete_native_amount':str(values[0])}
                            if conflict not in conflicts:conflicts.append(conflict)
                        break
            for child in node.values():
                if isinstance(child,(dict,list)):visit(child)
    visit(evidence)
    return conflicts


def price_anchor_references(evidence):
    result=[]
    def visit(node):
        if isinstance(node,list):
            for child in node:visit(child)
        elif isinstance(node,dict):
            raw_ids=([node['anchor_product_id']] if 'anchor_product_id' in node else
                node.get('product_ids',[]) if 'normalized_price_minor' in node else [])
            ids=[]
            for raw in raw_ids:
                try:ids.append(UUID(str(raw)))
                except (ValueError,TypeError,AttributeError):pass
            if ids:
                result.append({'product_ids':ids,'source_urls':node.get('source_urls') or ([node['source_url']] if node.get('source_url') else []),
                    'reference_price_minor':node.get('reference_price_minor'),
                    'record_id':node.get('reference_price_id') or node.get('price_record_id')})
            for child in node.values():
                if isinstance(child,(dict,list)):visit(child)
    visit(evidence)
    return result


def price_anchor_ids(evidence):
    return {pid for anchor in price_anchor_references(evidence) for pid in anchor['product_ids']}
