"""Owner-authored amounts. Consume the whole token before conversion to wire types."""
from decimal import Decimal
import math
import re

TOKEN=r'[+−-]?[0-9]+(?:(?:[ \u00a0\u202f]+|[.,])[0-9]+)*'
AMOUNT=re.compile(r'(?<![\w.,])'+TOKEN+r'(?!\w|[.,]\d)')
LIMIT=r'(?:меньше|менее|fewer than|less than|below|<)\s*('+TOKEN+r')(?!\w|[.,]\d)'
BOUND=re.compile(LIMIT,re.I)
GROUP=r'\b(?:групп\w*|наблюден\w*|исход\w*|groups?|observations?|samples?)\b'
MAX=2**53-1


def parse(raw,*,integer=False,decimal=None):
    if type(raw) not in (int,float,str):raise ValueError('type')
    text=str(raw).strip().replace('−','-')
    if len(text)>48 or not re.fullmatch(TOKEN,text):raise ValueError('number')
    if decimal is None and re.fullmatch(r'[+-]?[1-9]\d{0,2}[,.]\d{3}',text):raise ValueError('ambiguous')
    if decimal:
        sep=',' if decimal=='.' else '.'
        if sep in text:
            if not re.fullmatch(r'[+-]?\d{1,3}(?:'+re.escape(sep)+r'\d{3})+(?:'+re.escape(decimal)+r'\d+)?',text):raise ValueError('group')
            text=text.replace(sep,'')
    if not re.fullmatch(r'[+-]?(?:\d+|\d{1,3}(?:[ \u00a0\u202f]\d{3})+)(?:[.,]\d+)?',text):raise ValueError('group')
    amount=Decimal(''.join(text.split()).replace(',','.'))
    if abs(amount)>MAX or not amount.is_finite():raise ValueError('unsafe')
    if amount==amount.to_integral_value():return int(amount)
    if integer:raise ValueError('fraction')
    value=float(amount)
    if not math.isfinite(value) or Decimal(str(value))!=amount:raise ValueError('precision')
    return value


def size(text):
    matches=BOUND.findall(text)
    if len(matches)!=1:return None
    try:value=parse(matches[0],integer=True)
    except ValueError:return None
    return value if value>=0 else None


def unit(text):
    kinds={'count':GROUP+r'|\b(?:строк\w*|фрагмент\w*|rows?|clips?|items?)\b',
           's':r'\b(?:секунд\w*|сек|seconds?|sec)\b','px':r'\b(?:px|пиксел\w*|pixels?)\b',
           '₽':r'₽|\b(?:руб\w*|roubles?|rub)\b','€':r'€|\beur\b','$':r'\$|\busd\b','%':'%'}
    found=[key for key,pattern in kinds.items() if re.search(pattern,text,re.I)]
    return found[0] if len(found)==1 else None


# The comparison is interpreted on the owner's side of the predicate.
# Only after complementing a hide condition can we compile a minimum.
SHOW=r'\b(?:показыв\w*|покаж\w*|отображ\w*|видн\w*|show|display)\b'
HIDE=r'\b(?:скр\w*|не (?:показыв\w*|счит\w*|отображ\w*)|hide|suppress|do not show)\b'
OPS={'ge':r'не (?:меньше|менее)|не ниже|начиная с|at least|from|>=|≥',
     'le':r'не (?:больше|более)|at most|<=|≤',
     'gt':r'больше|более|свыше|more than|greater than|above|>',
     'lt':r'меньше|менее|fewer than|less than|below|<'}
PREDICATE=re.compile('(?:'+'|'.join('(?P<'+k+'>'+v+')' for k,v in OPS.items())+
                     r')\s*(?P<n>'+TOKEN+r')(?!\w|[.,]\d)',re.I)


def visibility(text,*,known=False):
    hide=re.search(HIDE,text,re.I)
    if not hide and not re.search(SHOW,text,re.I):return
    if not known and not re.search(GROUP,text,re.I):return
    matches=list(PREDICATE.finditer(text))
    reverse=re.search(r'(?P<n>'+TOKEN+r')\s+(?:и меньше|или меньше|or less)\b',text,re.I)
    if not matches and not reverse:return
    rest=re.sub(GROUP,' ',text,flags=re.I)
    if unit(rest) not in (None,'count') or len(matches)+bool(reverse)!=1:raise ValueError('quantity')
    if reverse:op='le'
    else:op=next(k for k in OPS if matches[0][k])
    n=parse((reverse or matches[0])['n'],integer=True)
    visible={'lt':'ge','le':'gt','gt':'le','ge':'lt'}[op] if hide else op
    if visible not in ('ge','gt') or n<0:raise ValueError('operator')
    minimum=n+int(visible=='gt')
    if minimum>MAX:raise ValueError('overflow')
    return dict(fragment=text,action='hide' if hide else 'show',operator=op,inclusive=op in ('le','ge'),
                threshold=n,domain='integer',unit='count',minimum=minimum,keep_count=True,
                missing='preserve',visible=visible)


def minimum_text(n,lang):
    return {'ru':f'В группах меньше {n} наблюдений сохранять количество, показатель не показывать.',
            'de':f'Bei weniger als {n} Beobachtungen Anzahl beibehalten und Kennzahl ausblenden.'}.get(
                lang,f'For groups with fewer than {n} observations keep the count and suppress the measure.')

