"""Task-only readings. Detect scope on the original spelling before stemming."""
import json
import re
from functools import lru_cache
from typing import NamedTuple
from .search.normalize import tokens, variants, _LAYOUT

STOP=set(tokens('find show please with and for the from this that get result text value data '
                'найти покажи показать для это или нужно пожалуйста данные результат текст значение'))
NEGATIVE=set('no not without exclude excluding except never neither nor не без исключить исключи исключите исключая кроме нельзя'.split())
_LINK={'and','or','и','или','либо','nor','ни'}
_SWITCH={'but','но','зато','затем','потом','then','plus','далее'}
_COMMAND=re.compile(r'(?:show|find|get|include|count|calculate|compute|list|display|summari[sz]e|'
                    r'add|use|export|print|sort|including|покажи|найди|добавь|включи|выведи|'
                    r'включ(?:ить|айте|ай|ать|ите)|учитыва(?:йте|й|ть)|добавлять|добавить|'
                    r'учти|[а-я]+(?:читай|жите|руй|чтите|читайте|лите|зать|читать))$')
_UNIT=re.compile(r"<=|>=|!=|==|\d{4}[-–—]\d{4}\b|°[CFС]|(?:не|без|исключая|кроме|not|without)(?=-)|\w+(?:[.ʼ’'-]\w+)*|\r\n|[\r\n]|[^\S\r\n]+|[^\s]",re.I)
_OPEN={'(':')','[':']','{':'}','«':'»','"':'"','“':'”',"'":"'"}
_SEPARATORS={',',':','•','·','*'}
_MEASURES=set('MB Mb GB Gb KB Kb TB Tb МБ Мб ГБ Гб кг км см мм м мл мс л г kg g km cm mm m ml ms s USD EUR °C °F'.split())


_SPELLED={
    'USD':'usd dollar dollars доллар доллара долларов долларах',
    'EUR':'eur euro euros евро', 'CAD':'cad', 'GBP':'gbp',
    'RUB':'rub rur rouble roubles ruble rubles руб рубль рубля рублей рублях',
    'CNY':'cny yuan юань юаня юаней юанях',
    'kg':'кг kg kilogram kilograms килограмм килограмма килограммов килограммах',
    'g':'г g gram grams грамм грамма граммов граммах',
    'lb':'lb lbs pound pounds фунт фунта фунтов фунтах',
    '%':'% percent процент процента процентов процентах',
    '°C':'°c °с', '°F':'°f',
    's':'s sec secs second seconds сек секунда секунды секунд секунду',
    'ms':'ms мс millisecond milliseconds миллисекунда миллисекунды миллисекунд',
    'min':'min mins minute minutes мин минута минуты минут минуту',
    'h':'h hr hrs hour hours ч час часа часов',
    'km':'km км kilometer kilometers kilometre kilometres километр километра километров',
    'oz':'oz ounce ounces унция унции унций', 't':'ton tons tonne tonnes тонна тонн тонны',
    'INR':'inr rupee rupees рупия рупии рупий', 'JPY':'jpy yen иена иены иен',
    'KZT':'kzt тенге', 'UAH':'uah гривна гривны гривен',
    'peso':'peso pesos песо', 'franc':'franc francs франк франка франков'
}
_UNIT_NAMES={word:name for name,words in _SPELLED.items() for word in words.split()}
_ATTACHED=re.compile(r'(\d+(?:\.\d+)?)([^\W\d_]+)')


def measure(raw):
    return _UNIT_NAMES.get(raw.casefold(),raw if raw in _MEASURES else None)


class Term(NamedTuple):
    start:int
    end:int
    raw:str
    word:str
    kind:str


def lex(text):
    for m in _UNIT.finditer(text):
        raw=m[0]
        word=raw.casefold().replace("’","'").replace("ʼ","'")
        if word=="don't":word='not'
        if raw.isspace():
            if raw not in ('\r','\n','\r\n'):continue
            kind='line'
        elif '_' in word:kind='identifier'
        elif name:=measure(raw):
            kind='unit'
            word=name
        elif word[0].isdigit():
            suffix=_ATTACHED.fullmatch(raw)
            if suffix and (name:=measure(suffix[2])):
                split=m.start()+suffix.start(2)
                yield Term(m.start(),split,suffix[1],suffix[1],'number')
                yield Term(split,m.end(),suffix[2],name,'unit')
                continue
            kind='number'
        elif raw in {'$','¥','£','€','₽','°'}:kind='unknown'
        elif word.startswith('v') and word[1:2].isdigit():kind='version'
        elif word.isalpha() and _COMMAND.fullmatch(word):kind='command'
        elif word[0].isalnum():kind='word'
        else:kind='operator'
        yield Term(*m.span(),raw,word,kind)


class Reading(NamedTuple):
    names:tuple
    meaning:tuple
    unsure:frozenset
    attributes:tuple


class Attribute(NamedTuple):
    subject:str
    role:str
    negative:bool
    operator:str
    value:str
    unit:str


_THRESHOLDS={'over':'gt','above':'gt','below':'lt','under':'lt','более':'gt','менее':'lt',
             'больше':'gt','меньше':'lt','выше':'gt','ниже':'lt','>':'gt','<':'lt',
             '≥':'ge','>=':'ge','≤':'le','<=':'le','=':'eq','==':'eq','равно':'eq','≠':'ne','!=':'ne'}
_VERSION={'version','versions','версия','версии','версию'}
_CALENDAR={'year','years','год','года','году','лет','гг'}
_BASES={w:u for u,words in {
    'day':'day days сутки суток день дня дней',
    'week':'week weeks неделя неделю недели недель',
    'month':'month months месяц месяца месяцев',
    'year':'year years год года лет',
    'person':'person persons people человека человек',
}.items() for w in words.split()}
_RATE={'per','/','на','за','в'}
_IDENTIFIER={'id','identifier','идентификатор','код','code','номер','number'}
_YEAR_RANGE=re.compile(r'(\d{4})[-–—](\d{4})')


def object_term(word):
    # Russian genitive plural can insert a fleeting vowel before -к.
    return re.sub(r'(?<=[бвгджзклмнпрстфхцчшщ])о(?=к$)','',word) if len(word)>=5 else word


_COMPOUND={
    ('at','least'):'≥', ('at','most'):'≤', ('not','less','than'):'≥',
    ('not','more','than'):'≤', ('no','more','than'):'≤', ('no','less','than'):'≥',
    ('equal','to'):'=', ('not','equal','to'):'≠', ('more','than'):'>', ('less','than'):'<',
    ('не','менее'):'≥', ('не','меньше'):'≥', ('не','более'):'≤', ('не','больше'):'≤',
    ('не','ниже'):'≥', ('не','выше'):'≤', ('не','равно'):'≠'
}
_DECIMAL=re.compile(r'(\d+)(?:([,.])(\d+))?')
_SIGN={'+','-','−'}


def magnitude(word):
    """Canonical decimal digits, without a locale or binary floating point."""
    m=_DECIMAL.fullmatch(word)
    if not m or len(word)>48:return None
    whole,sep,fraction=m.groups()
    if sep==',' and len(fraction)==3 and len(whole)<=3 and whole!='0':return None
    tail=(fraction or '').rstrip('0')
    return (whole.lstrip('0') or '0')+('.'+tail if tail else '')


def numeric_units(value,units):
    # The scanner has already recognized list markers, version strings and periods.
    # A wrapped comparison still owns its operand. Whitespace in a grouped
    # literal is checked separately against the source offsets.
    units=[t for n,t in enumerate(units) if not (
        t.kind=='line' and 0<n<len(units)-1 and
        (units[n-1].word in _THRESHOLDS or units[n+1].kind in ('number','unit') or
         units[n+1].word in _SIGN or units[n-1].word in _SIGN))]
    i=0
    while i<len(units):
        t=units[i]
        w=t.word
        if t.kind=='word':
            if w in {'до','от','свыше'} and i+1<len(units) and (units[i+1].kind=='number' or units[i+1].word in _SIGN):
                t=t._replace(kind='operator',word={'до':'≤','от':'≥','свыше':'>'}[w])
            for n in (3,2):
                if i+n>=len(units):continue
                sign=_COMPOUND.get(tuple(x.word for x in units[i:i+n]))
                if sign and (units[i+n].kind=='number' or units[i+n].word in _SIGN):
                    end=units[i+n-1].end
                    t=Term(t.start,end,value[t.start:end],sign,'operator')
                    i+=n-1
                    break
        i+=1
        if t.kind=='number' and i+1<len(units) and units[i].word in {'-','–','—'}:
            right=units[i+1]
            if len(w)==len(right.word)==4 and w.isdigit() and right.word.isdigit():
                t=Term(t.start,right.end,value[t.start:right.end],w+'-'+right.word,'number')
                i+=2
        if t.kind=='number' and _YEAR_RANGE.fullmatch(t.word):
            yield t._replace(word=re.sub('[-–—]','-',t.word))
            continue
        sign=''
        if t.word in _SIGN and i<len(units) and units[i].kind=='number':
            prev=units[i-2] if i>1 else None
            if prev and (prev.kind=='number' or prev.word in _SIGN or
                         len(prev.word)==1 and prev.word.isalpha() and t.end<units[i].start):
                yield t._replace(kind='unknown')
                continue
            sign=t.word
            t=Term(t.start,units[i].end,value[t.start:units[i].end],units[i].word,'number')
            i+=1
        if t.kind=='number':
            if t.word.isdigit() and len(t.word)<=3 and not (i>1 and units[i-2].word in _VERSION):
                groups=[t.word]
                end=t.end
                while (i<len(units) and units[i].kind=='number' and
                       value[end:units[i].start] in (' ','\u00a0','\u202f') and
                       re.fullmatch(r'\d{3}(?:\.\d+)?',units[i].word)):
                    groups.append(units[i].word)
                    end=units[i].end
                    i+=1
                    if '.' in groups[-1]:break
                if len(groups)>1:
                    t=Term(t.start,end,value[t.start:end],''.join(groups),'number')
            if (i+1<len(units) and units[i].word==',' and t.end==units[i].start
                    and units[i].end==units[i+1].start and units[i+1].word.isdigit()
                    and t.word.isdigit()):
                end=units[i+1].end
                t=Term(t.start,end,value[t.start:end],t.word+','+units[i+1].word,'number')
                i+=2
            digits=magnitude(t.word)
            if digits is None:
                t=t._replace(kind='unknown')
            elif not (i>1 and units[i-2].word in _VERSION):
                t=t._replace(word=('-' if sign in ('-','−') and digits!='0' else '')+digits)
        yield t


_DISTRIBUTIVE={'each','every','каждую','каждый','каждого','каждое','каждые','каждых'}
_BOUNDARY={'включительно','исключительно','inclusive','exclusive'}
_MAX_BASES=16


def dimension_words(units,start):
    """Read a bounded nominal group, stopping before a new subject or predicate."""
    i=start
    while i<len(units):
        part=units[i]
        if part.kind=='unit':
            i+=1
            break
        if (part.kind!='word' or part.word in _LINK|_SWITCH|NEGATIVE|_RATE|_MODIFIERS|
                _EXCLUDE|_POSTFIX|_NEGATED_ACTION|_VERSION|_THRESHOLDS.keys()|_BOUNDARY|
                {'with','со','исключением','of','by','from','than'}):
            break
        if i+1<len(units) and (units[i+1].kind=='number' or units[i+1].word in _THRESHOLDS):
            break
        i+=1
        if part.word in _BASES or i-start>8:break
    return i


def dimension_key(parts,base=False):
    # Keep literal spellings apart from canonical symbols, including MB vs Mb.
    head=parts[-1]
    name=head.word if head.kind=='unit' else (_BASES.get(head.word) if base else None)
    return [name or ['literal',head.word],[t.word for t in parts[:-1]]]


def rate_separator(units,index):
    """A dot within a rate can terminate an abbreviation, not the rate itself."""
    if (index and index+1<len(units) and units[index].word=='.'
            and units[index-1].kind in ('word','unit')
            and units[index-1].end==units[index].start
            and units[index+1].word in _RATE
            and not units[index+1].raw[0].isupper()):
        return index+1
    return index


def dimensions(units):
    """Reduce each local rate to one typed unit before lexical folding."""
    i=0
    while i<len(units):
        number=units[i]
        i+=1
        yield number
        if number.kind!='number' or i==len(units) or _YEAR_RANGE.fullmatch(number.word):continue
        if i>1 and units[i-2].word in _IDENTIFIER|_VERSION:continue
        start=i
        if units[i].word=='с':
            units[i]=units[i]._replace(kind='unit',word='s')
        if len(number.word)==4 and number.word.isdigit() and units[i].word in _CALENDAR:continue
        i=dimension_words(units,i)
        parts=units[start:i]
        numerator=dimension_key(parts) if parts else None
        complete=len(parts)<=8 and not any(t.kind=='word' and t.raw.isupper() for t in parts)
        bases=[]
        if parts:i=rate_separator(units,i)
        while i<len(units) and units[i].word in _RATE:
            if (not parts and units[i].word in {'в','на','за'} and
                    (i+1==len(units) or units[i+1].word not in _BASES and units[i+1].kind!='unit')):
                break
            if (units[i].word in {'в','за','на'} and i+1<len(units) and
                    re.fullmatch(r'\d{4}',units[i+1].word) and
                    (i+2==len(units) or units[i+2].word in {'году','год','гг'})):
                break
            i+=1
            factor='1'
            if i<len(units) and units[i].kind=='number':
                factor=units[i].word
                i+=1
            if i<len(units) and units[i].word in _DISTRIBUTIVE:i+=1
            end=dimension_words(units,i)
            if (end==i or end-i>8 or len(bases)>=_MAX_BASES or not _DECIMAL.fullmatch(factor)
                    or factor=='0' or units[end-1].word in _DISTRIBUTIVE):
                complete=False
                break
            bases.append([factor,*dimension_key(units[i:end],base=True)])
            i=rate_separator(units,end)
        if i+1<len(units) and units[i].word in {'не','not'} and units[i+1].word in _BOUNDARY:
            complete=False
            i+=2
        elif i<len(units) and units[i].word in _BOUNDARY:
            complete &= units[i].word in {'включительно','inclusive'}
            i+=1
        if i==start:continue
        # Compact JSON gives unambiguous field boundaries inside the existing
        # unit slot. Atomic known measures keep their original public spelling.
        key=(parts[0].word if len(parts)==1 and parts[0].kind=='unit' and not bases else
             json.dumps([numerator,bases],ensure_ascii=False,separators=(',',':')))
        raw=' '.join(t.raw for t in units[start:i])
        yield Term(units[start].start,units[i-1].end,raw,key,'unit' if complete else 'unknown')


def attributes(group,links):
    subject=''
    operator=None
    version=False
    for i,(term,_,semantic,neg,_) in enumerate(group):
        w=term.word
        if operator and term.kind!='number':
            yield Attribute(subject,'unknown',neg,'','','')
            operator=None
        if w in _THRESHOLDS:
            operator=_THRESHOLDS[w]
            continue
        if w in _VERSION:
            version=True
            continue
        unit=value=''
        if term.kind=='unknown':
            yield Attribute(subject,'unknown',neg,'','','')
            continue
        if term.kind=='number' and not operator and i and group[i-1][0].word in _IDENTIFIER:
            role='identifier'
            value=w
        elif term.kind=='version' or version and term.kind=='number':
            role='version'
            value=w.removeprefix('v')
        elif term.kind=='number':
            if i and group[i-1][0].kind=='number':
                yield Attribute(subject,'unknown',neg,'','','')
            next_term=group[i+1][0] if i+1<len(group) else None
            if next_term and next_term.kind=='unit':
                unit=next_term.word
                role='quantity'
            elif _YEAR_RANGE.fullmatch(w):
                role='year'
                w=re.sub('[-–—]',':',w)
            else:
                before=group[i-1][0].word if i else ''
                calendar=(before in _CALENDAR|{'в','за','in','for'} or
                          next_term and next_term.word in _CALENDAR)
                role='year' if not operator and calendar and len(w)==4 and w.isdigit() else 'quantity'
            value=w
        elif term.kind=='unit' or 'unit:'+term.raw in semantic:
            if i and group[i-1][0].kind=='number':continue
            unit=term.word
            role='unit'
        else:
            if semantic and term.kind!='command':
                subject=semantic[0]
                operator=None
                version=False
            continue
        yield Attribute(subject,role,neg,operator or 'eq',value,unit)
        operator=None
        version=role=='version'
    if operator:yield Attribute(subject,'unknown',neg,'','','')


def significance(term,prev):
    if term.word in _THRESHOLDS:return ()
    if term.kind=='identifier':
        # Identifier segments may help port retrieval, but are not assertions.
        return (term.word, *('port:'+part for part in tokens(term.word.replace('_',' '))))
    if term.kind=='unit' or term.word=='с' and (prev.isdigit() or prev=='в'):
        return ('unit:'+term.word,)
    if term.kind in ('version','number'):return (term.word,)
    if term.word in {'в','на','за','из','of','in','to','a','an','do','с','со','у','к','by','on'}:return ()
    return tuple(object_term(w) for w in tokens(term.word) if w not in STOP and (len(w)>1 or term.raw.isupper()))


_POSTFIX={'excluded','omitted','skipped','discarded','исключены','исключена','исключено','исключён','исключен'}
_NEGATED_ACTION={'include','included','count','counted','add','added','use','used','нужно','надо','нужны','нужен','нужна','учтены','учтён','включён','включены',
                 'включаться','учитываться','брать','включать','включить','включают','включай','включайте','учитывай','учитывать','учитывайте','добавлять'}
_EXCLUDE={'exclude','skip','omit','discard','исключаем','исключают','пропусти','пропустить','исключать','исключи','исключить','исключай','исключайте','исключите'}
_QUOTES={'"',"'",'»','”'}


def structural(value):
    # Fold only structural continuations. Keep source coordinates and real sentence breaks.
    raw=list(lex(value))
    units=[]
    i=0
    numbered=False
    while i<len(raw):
        t=raw[i]
        i+=1
        line=not units or units[-1].kind=='line'
        if t.kind=='line' and units and units[-1].kind=='line':
            units[-1]=units[-1]._replace(end=t.end,raw='\n\n')
            continue
        if (line or numbered or units[-1].word==':') and i<len(raw) and t.word.isdigit() and len(t.word)<=3:
            stop=raw[i]
            if stop.word in {'.',')'} and stop.end<len(value) and value[stop.end].isspace():
                t=Term(t.start,stop.end,value[t.start:stop.end],'•','marker')
                numbered=True
                i+=1
        if line and t.word in {'-','—','–'} and t.end<len(value) and value[t.end].isspace() and units:
            t=t._replace(word='•',kind='marker')
        if t.word in {';','!','?','.'}:numbered=False
        units.append(t)
    return list(dimensions(list(numeric_units(value,units))))


# A prepositional phrase or a parenthetical note can qualify an existing
# object. Neither is evidence for reversing the direction of a predicate.
_MODIFIERS={'вообще','даже','после','до','из-за','перед','заранее','никогда','сейчас','позже','сегодня',
            'under','even','before','after','ever','at','при','в','во','на','при','для','к','по','in','into','for','during','on','to','from'}
_LIST_START={':','•','*','·'}


def joins_predicate(left,right):
    return ((left=='за' and right=='исключением') or
            (left in {'must','shall','should','may','can'} and right=='not') or
            (left in {'не','not'} and right in {'быть','be','надо','нужно','следует'}) or
            (left in {'быть','be'} and right in _NEGATED_ACTION) or
            (left in _NEGATED_ACTION and right in {'не','нельзя'}))


_PROHIBIT={'нельзя','запрещено','запрещается','cannot',"can't",'never'}
_AUXILIARY={'must','should','shall','may','can','to','be','are','is','быть','должны','должна',
            'должен','должно','следует','строго','обязательно','required'}
_DENIAL={'не','not'}|_PROHIBIT
_ACTIONS=_NEGATED_ACTION|_EXCLUDE|_POSTFIX
_OPTIONAL={'необязательно','optionally'}
_MODAL=_AUXILIARY|_DENIAL|_OPTIONAL|{'нужно','надо'}


def object_end(units,start):
    # An unbroken list may have one shared modal after its last noun.
    # A new clause or another predicate terminates the local argument.
    end=start
    while end<len(units):
        t=units[end]
        if t.word in _LINK or t.word==',':
            if end==start or end+1>=len(units):break
            following=units[end+1]
            if (following.kind not in ('word','identifier','unit')
                    or following.word in _MODAL|_ACTIONS|_SWITCH|NEGATIVE):break
        elif (t.kind not in ('word','identifier','unit')
              or t.word in _SWITCH|_ACTIONS|NEGATIVE|_PROHIBIT|_OPTIONAL):
            break
        end+=1
    return end


def bound_actions(units):
    """Resolve modality around a verb before deciding which side holds its object."""
    i=0
    quote=None
    while i<len(units):
        t=units[i]
        if quote or _OPEN.get(t.word) in _QUOTES:
            quote=None if quote==t.word else quote or _OPEN[t.word]
            yield t
            i+=1
            continue
        start=i
        while i<len(units) and units[i].word in _MODAL:i+=1
        if i==len(units) or units[i].word not in _ACTIONS:
            if i==start:i+=1
            yield from units[start:i]
            continue
        verb=units[i]
        i+=1
        end=object_end(units,i)
        stop=end
        if end<len(units) and units[end].word in _PROHIBIT|_OPTIONAL:
            stop+=1
        elif (end+1<len(units) and units[end].word=='не' and
              units[end+1].word in {'нужно','надо','следует','обязательно'}):
            stop+=2
        modal={x.word for x in units[start:i-1]}
        if stop>end:
            modal.update(x.word for x in units[end:stop])
            while end>i and units[end-1].word in _AUXILIARY:end-=1
        else:
            end=stop=i
        denied=bool(modal & _DENIAL)
        excludes=verb.word in _EXCLUDE|_POSTFIX
        if modal & _OPTIONAL or denied and modal & {'обязательно','required'}:
            yield verb._replace(kind='optional')
        elif denied and not excludes:
            yield t._replace(word='not',kind='word')
            yield verb
        elif denied:
            yield verb._replace(word='include',kind='command')
        else:
            yield verb
        yield from units[i:end]
        i=stop


def predicate_units(units):
    """Group compound predicates while their verb and local object are visible."""
    i=0
    while i<len(units):
        t=units[i]
        i+=1
        w=t.word
        following=units[i].word if i<len(units) else ''
        # A contrastive conjunction after a comma starts its own predicate.
        # Do not treat a stand-alone letter in a label as a conjunction.
        if w=='а' and i>1 and units[i-2].word==',':
            yield t._replace(word='но')
            continue
        if w=='за' and following=='исключением':
            yield Term(t.start,units[i].end,'за исключением','кроме','word')
            i+=1
            continue
        if w=='leave':
            end=i
            while end<len(units) and units[end].kind in ('word','unit','identifier') and units[end].word not in _SWITCH:
                if units[end].word=='out':break
                end+=1
            if end<len(units) and units[end].word=='out':
                yield t._replace(word='exclude')
                yield from units[i:end]
                i=end+1
                continue
        if (w in {'в','во','into','in'} and i>1 and i+2<len(units) and
                units[i-2].kind in ('word','identifier') and units[i].kind=='word' and
                units[i+1].word in _DENIAL and units[i+2].word in _ACTIONS):
            i+=1
            continue
        # A parenthetical qualification does not replace the preceding object.
        if w in {'(','['} and i>1 and units[i-2].kind in ('word','identifier'):
            j=i
            while j<len(units) and units[j].kind=='word' and units[j].word not in NEGATIVE|_LINK|_EXCLUDE:
                j+=1
            if j+1<len(units) and units[j].word==_OPEN[w] and units[j+1].word in _EXCLUDE|_NEGATED_ACTION|{'не','not'}:
                i=j+1
                continue
        yield t


def predicates(units):
    """Resolve predicate direction with line and list boundaries still present."""
    joined=[t for n,t in enumerate(units) if not (
        t.kind=='line' and 0<n<len(units)-1 and joins_predicate(units[n-1].word,units[n+1].word))]
    units=list(bound_actions(list(predicate_units(joined))))
    i=0
    quote=None
    while i<len(units):
        t=units[i]
        i+=1
        if quote:
            if t.word==quote:quote=None
        elif _OPEN.get(t.word) in _QUOTES:
            quote=_OPEN[t.word]
        elif t.word in {'не','not'}:
            prior=i-2
            j=i
            if j<len(units) and units[j].kind=='line':j+=1
            if j<len(units) and units[j].word in _NEGATED_ACTION:
                action=units[j]
                i=j+1
                k=i
                while k<len(units) and (units[k].kind in ('line','marker') or units[k].word in _LIST_START):
                    k+=1
                following=units[k] if k<len(units) else None
                right=following and (following.word in _QUOTES|{'«','“'} or (
                    following.kind not in ('command','operator') and
                    following.word not in _LINK|_SWITCH|_MODIFIERS|NEGATIVE|_EXCLUDE))
                if following and following.word in {'(','['}:
                    # Parentheses fill a vacant object slot. After a
                    # completed group the same punctuation can be an aside.
                    if prior>=0 and units[prior].word=='do':prior-=1
                    right=(prior<0 or units[prior].kind in ('command','line','marker') or
                           units[prior].word in _LINK|_SWITCH|_SEPARATORS|{'.','!','?',';'})
                # A new line can supply a missing operand, but an object
                # followed by its own verb belongs to the next statement.
                if right and k>i and units[i].kind=='line':
                    for j in range(k,len(units)):
                        item=units[j]
                        if item.kind=='line' or item.word in _SWITCH|_SEPARATORS|{'.',';'}:break
                        if item.kind=='command':
                            right=False
                            break
                yield Term(t.start,action.end,t.raw+' '+action.raw,action.word,
                           'exclude_right' if right else 'exclude_left')
                continue
        elif t.word in _EXCLUDE and (i<2 or units[i-2].word not in {'не','not'}):
            if i==len(units) or units[i].word in _MODIFIERS|{'.',';','!','?'}:
                t=t._replace(kind='exclude_left')
        yield t


def connected(units):
    for i,t in enumerate(units):
        if t.kind=='line' and i and i+1<len(units):
            before,after=units[i-1],units[i+1]
            if (before.kind=='exclude_right' or after.kind=='exclude_left' or
                    before.word in NEGATIVE|_LINK|_SEPARATORS|set(_OPEN)|_EXCLUDE or
                    after.word in _LINK|_SEPARATORS|_POSTFIX):
                continue
        yield t


class Operand(NamedTuple):
    term:Term
    depth:int
    negative:bool
    uncertain:bool
    previous:str


class Phrase(NamedTuple):
    separator:str
    objects:tuple
    links:tuple
    predicate:str
    negate_from:int


def phrases(value):
    terms=list(connected(list(predicates(structural(value)))))
    stack=[]
    negative=verb=prefix=ambiguous=False
    last=separator=''
    objects=[]
    links=[]
    clauses=[]
    optional=False
    def flush(predicate='',postfix=False):
        nonlocal separator,optional
        optional=False
        if objects:
            start=len(objects)
            if postfix:
                # A single detached topic at the start of the statement is not
                # part of a list following an already established topic.
                detached=not clauses and len(links)==1 and links[0][1]==','
                start=links[0][0] if detached else 0
            clauses.append(Phrase(separator,tuple(objects),tuple(links),predicate,start))
        separator=predicate
        objects.clear()
        links.clear()

    aside=None
    skip=qualifier=False
    for i,t in enumerate(terms):
        w=t.word
        if skip:
            skip=False
            last=w
            continue
        following=terms[i+1].word if i+1<len(terms) else ''
        quoted=stack and stack[-1][0] in _QUOTES
        if aside:
            if w==aside or w in NEGATIVE|_SWITCH|_LINK|_EXCLUDE or t.kind!='word':
                aside=None
            elif w not in _THRESHOLDS:
                continue
        if not quoted and not stack:
            if w=='ни' and following in _MODIFIERS and last in _NEGATED_ACTION|_POSTFIX:
                qualifier=True
                continue
            if w in {'(','['} and following not in _LINK and (
                    not negative and last in _NEGATED_ACTION|_POSTFIX or negative and verb and objects):
                aside=_OPEN[w]
            if t.kind in {'line','command','exclude_left','exclude_right'} or w in _SEPARATORS|_SWITCH|NEGATIVE|_EXCLUDE|{'.',';','!','?'}:
                qualifier=False
            elif w in _MODIFIERS and ((negative and verb and objects) or last in _NEGATED_ACTION|_POSTFIX):
                qualifier=True
            if qualifier and t.kind=='word' and (w not in _THRESHOLDS or
                    i+1<len(terms) and terms[i+1].kind=='word'):
                continue
        if stack and w==stack[-1][0]:
            if not quoted and not stack[-1][-1]:flush(w)
            _,negative,verb,ambiguous,_=stack.pop()
            prefix=False
        elif not quoted and w in _OPEN:
            coordinated=following in _LINK and bool(objects)
            if _OPEN[w] not in _QUOTES and not coordinated:flush(w)
            stack.append((_OPEN[w],negative,verb,ambiguous,coordinated))
            negative=negative or prefix
            prefix=False
        elif not quoted and (t.kind=='line' and not stack and not prefix or w in ('.','?','!',';') or w in _SWITCH):
            flush(t.raw if t.kind=='line' else w)
            negative=verb=prefix=ambiguous=False
        elif not quoted and w in _SEPARATORS:
            if w==',' and objects:links.append((len(objects),w))
            elif w==':' or w=='•':flush(w)
        elif not quoted and t.kind!='unknown' and w in ('-','–','−','—','минус','minus'):
            separate=not i or terms[i-1].end!=t.start or last in '([,:;'
            arithmetic=len(last)==len(following)==1 and last.isalpha()
            if w in ('минус','minus','—'):
                ambiguous=True
            elif separate and following and (following[0].isalpha() or following in _OPEN) and not arithmetic:
                prefix=True
        elif not quoted and t.kind=='optional':
            if objects and (not following or following in _SWITCH|_SEPARATORS|{'.',';'}):
                objects[:]=[x._replace(uncertain=True) for x in objects]
            else:
                # The shared modality covers every object until a new clause.
                optional=True
        elif not quoted and (w in _POSTFIX or t.kind in ('exclude_left','exclude_right')):
            postfix=bool(objects) and last not in _SEPARATORS|_LINK and t.kind!='exclude_right'
            flush(w,postfix)
            negative=verb=not postfix
        elif not quoted and w in {'not','не'} and following in {'only','только'}|_EXCLUDE:
            # Negation of the predicate itself, not parity of all operators.
            flush()
            negative=verb=False
            skip=True
        elif not quoted and w in NEGATIVE|_EXCLUDE:
            flush()
            negative=True
            verb=w in ('не','not','нельзя','never')
        elif not quoted and w in ('with','с','со') and not (w=='с' and (last.isdigit() or last=='в')):
            if not verb:negative=False
        elif not quoted and w in _LINK:
            if objects:links.append((len(objects),w))
        elif t.kind not in {'operator','line','marker'} or w in _THRESHOLDS:
            if not quoted and t.kind=='command' and last in _LINK|_SEPARATORS:
                flush()
                negative=verb=ambiguous=False
            objects.append(Operand(t,len(stack),negative or prefix,ambiguous or optional,last))
            prefix=False
            ambiguous=False
        last=w
    flush()
    return clauses


@lru_cache(maxsize=1024)
def parse(value):
    names=[set(),set()]
    meaning=[set(),set()]
    unsure=set()
    facts=set()
    for phrase in phrases(value):
        group=[]
        for i,operand in enumerate(phrase.objects):
            t=operand.term
            polarity=operand.negative or i>=phrase.negate_from
            label=tokens(t.raw if t.kind in {'unit','unknown'} else t.word)
            semantic=significance(t,operand.previous)
            names[polarity].update(label)
            meaning[polarity].update(semantic)
            if operand.uncertain:unsure.update((*label,*semantic))
            group.append((t,label,semantic,polarity,operand.uncertain))
        local=list(attributes(group,{pos for pos,_ in phrase.links}))
        if (any(w in {'or','или','либо'} for _,w in phrase.links) and
                any(a.role=='quantity' for a in local)):
            local.append(Attribute('','unknown',False,'','',''))
        facts.update(local)
    # A single identifier may itself be a function name. Connectors only
    # have a grammatical role in a phrase. Do not turn them into evidence
    # of purpose or discard a negative/uncertain reading.
    literal=value.strip()
    if not any(names) and not facts and not unsure and literal.isidentifier():
        names[0].update(tokens(literal))
    return Reading(tuple(map(frozenset,names)),tuple(map(frozenset,meaning)),frozenset(unsure),tuple(sorted(facts)))


def clauses(value, identifiers=False):
    r=parse(value)
    return r.names if identifiers else r.meaning


@lru_cache(maxsize=512)
def interpretations(raw):
    direct=parse(raw)
    # Choose structured readings once per string. A match on the title of
    # another operation must not reinterpret a sign, dimension or exclusion.
    alternate=parse(raw.casefold().translate(_LAYOUT))
    if direct.names[1] or direct.attributes or direct.unsure:
        if (not direct.names[1] and alternate.names[1] and
                not any(a.unit or a.operator!='eq' for a in direct.attributes)):
            return (alternate,)
        return (direct,)
    if alternate.names[1]:return (alternate,)
    forms=[direct,alternate]
    forms.extend(parse(v) for v in variants(raw)[2:])
    forms=[r for r in forms if not r.attributes and not r.names[1] and not r.unsure]
    return tuple(dict.fromkeys(forms))


def readings(raw, identifiers=False):
    return tuple(r.names if identifiers else r.meaning for r in interpretations(raw))


def best_reading(query, names, purpose=frozenset()):
    """Rank whole readings by lexical support, independent of polarity."""
    labels=names[0]|names[1]
    def support(r):
        vocabulary=r.names[0]|r.names[1]
        return (len(vocabulary & labels),len((r.meaning[0]|r.meaning[1]) & purpose))
    return max(interpretations(query),key=support)


def overlap(reading, labels):
    names,excluded=labels
    wanted,omitted=reading.names
    if omitted & names or wanted & excluded or excluded-omitted:
        return 0,False
    return len(wanted & names),bool(wanted) and wanted==names and omitted==excluded


def label_match(query,label):
    labels=clauses(label,True)
    return overlap(best_reading(query,labels),labels)


def label_conflict(query,label):
    names,excluded=clauses(label,True)
    wanted,omitted=best_reading(query,(names,excluded)).names
    return bool(omitted & names or wanted & excluded)
