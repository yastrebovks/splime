"""Track what was asked independently of word choice. No execution authority."""
import re

TOPICS=('population','missing','split','horizon','units','aggregation')
PREFIX='prerequisites:'
# Earlier chats saved numbered questions but no controller topic IDs.
_LEGACY={
    'missing':r'пропуск|отсутств\w*.{0,24}(?:пол[яе]|столбц|данны|значени)|(?:столбц|значени|данны).{0,32}отсутств|missing (?:data|values?|inputs?|columns?)',
    'split':r'(?:обуч|тренир).{0,68}(?:оцен|проверк|валидац)|\btrain(?:ing)?\b.{0,72}(?:evaluat|validat|test)',
    'population':r'какие (?:записи|строки|заявки|наблюдения).{0,32}(?:включ|учитыв)|which (?:rows|records).{0,32}(?:qualify|include)',
}
_LINE=re.compile(r'(?:^|\n)\s*(\d{1,2})[.)]\s*([^\n]+)')
_DELEGATE=re.compile(
    r'\b(?:по (?:своему|твоему|вашему) усмотрению|на (?:тво[её]|ваше) усмотрение|на (?:твой|ваш) выбор|'
    r'(?:реши|выбери|определи|предложи|раздели|дели|подбери|сделай|создавай)(?: их)? (?:сам[аи]?|самостоятельно)|как считаешь (?:лучше|нужным)|'
    r'you (?:choose|decide)|use your (?:own )?(?:judg[e]?ment|discretion)|up to you|your (?:choice|call))\b',re.I)
_SKIP=re.compile(
    r'^(?:(?:пожалуйста|please)[, ]+)?(?:продолж(?:и|ай|ить)|дальше|ид[её]м дальше|составь план|'
    r'пропуст(?:и|ить|им)|без (?:ответа|уточнений)|не знаю|затрудняюсь ответить|'
    r'continue|proceed|go ahead|skip|i (?:do not|don.t) know|not sure)'
    r'(?:\s+(?:без (?:этих |дополнительных )?(?:ответ\w*|уточнени\w*|вопрос\w*)|это|эти вопросы|'
    r'without (?:these |the |any )?(?:answers?|clarifications?|questions?)|this|these))?[.! ]*$',re.I)
_NEGATED=re.compile(r'\b(?:не|нет|никогда|never|not|don.t)\b',re.I)
_PROPOSALS={
    'ru':{
        'population':'Сохранить все записи. Для каждого показателя отдельно показать число подходящих записей и число неизвестных исходов.',
        'missing':'Проверить пропуски по каждому показателю. Считать долю только среди известных исходов, отдельно показать знаменатель и число пропусков. Неизвестные значения не заменять нулями. Отсутствующие поля не выдумывать.',
        'split':'Сначала проверить имеющуюся разметку выборок. Для независимой проверки оставить отдельные наблюдения, исключив их из обучения и настройки. Если разделение нельзя обосновать, остановиться до обучения.',
    },
    'en':{
        'population':'Keep all rows. Show eligible records and unknown outcomes separately for each measure.',
        'missing':'Check missing values for each measure. Use only known outcomes for rates. Show the denominator and missing count. Never substitute zero for unknown values or invent absent fields.',
        'split':'Check existing partition labels first. Reserve independent observations for evaluation and exclude them from training and tuning. Stop before training if the split cannot be justified.',
    },
}


def topics(answer):
    key=answer.get('key','')
    if key.startswith(PREFIX):
        return [k for k in key[len(PREFIX):].split(',') if k in TOPICS]
    if key:return []
    # Recover scope only. Words, numbers and suggestions in a question are never decisions.
    lines=_LINE.findall(answer.get('question',''))
    if not lines:
        question=answer.get('question','')
        matches=[k for k,pat in _LEGACY.items() if re.search(pat,question,re.I)]
        return matches if len(matches)==1 else []
    return [next((k for k,pat in _LEGACY.items() if re.search(pat,q,re.I)),None) for _,q in lines]


_MISSING_VALUE=re.compile(
    r'(?:\bнет\b|отсутств\w*|missing|blank|empty|not available).{0,50}'
    r'(?:значит|означа|счита|пропуска|не (?:дозрел|вызрел)|means?|indicates?|treat|skip)',re.I)
_CONTINUE=re.compile(
    r'(?:^|[,.!?]\s*)(?:(?:ну|давай|давайте|просто|ладно|ок|okay|just|please)\s+)*'
    r'(?:дальше|ид[её]м дальше|продолжай|продолжим|go ahead|move on|carry on|keep going)[.! ]*$',re.I)
_REFUSAL=re.compile(r'\b(?:не (?:надо|дели|решай|предлагай|выбирай|продолжай|пропускай)|never|do not|don.t)\b',re.I)


def deferred(text):
    if _REFUSAL.search(text) and not re.fullmatch(r"i (?:do not|don.t) know[.! ]*",text,re.I):return False
    return bool(_SKIP.fullmatch(text) or
                (_CONTINUE.search(text) and not _REFUSAL.search(text)) or
                re.match(r'^(?:я\s+)?не знаю[,.\s]|^i (?:do not|don.t) know\b',text,re.I))


def replies(info):
    """Bind numbered answers to their own topics, irrespective of order."""
    for answer in info.get('answers',[]):
        keys=topics(answer)
        if not keys:continue
        text=answer['text'].strip()
        numbered=_LINE.findall(text)
        if not numbered and len(keys)>1:
            # Route clauses before considering negation. A missing value is not a refusal.
            segments=re.split(r'(?:[.!?;]\s+|,\s*(?=(?:а |and )?(?:дели|реши|остальное|split|you decide)))',text,flags=re.I)
            for segment in segments:
                segment=segment.strip()
                if _REFUSAL.search(text) and _CONTINUE.search(segment):continue
                if not segment:continue
                focus=None
                if _MISSING_VALUE.search(segment) or re.search(r'пропуск|заполн|missing values',segment,re.I):focus='missing'
                elif re.search(r'раздел|разбиен|\bдели|\bsplit\b',segment,re.I):focus='split'
                for k in keys:
                    if k and (not focus or k==focus):yield k,segment,bool(focus)
            continue
        parts=[(keys[int(i)-1],s.strip()) for i,s in numbered if 0<int(i)<=len(keys)] if numbered else [(k,text) for k in keys]
        for key,part in parts:
            if not key:continue
            yield key,part,len(keys)==1 or bool(numbered)


def direct_answers(info):
    """Short answers can be meaningful only in the scope of the question."""
    values={}
    for key,part,focused in replies(info):
        if not focused:continue
        if key=='missing' and _MISSING_VALUE.search(part):
            values[key]=part[:512]
            continue
        if _NEGATED.search(part):continue
        if key=='split' and re.fullmatch(r'(?:по дат[ае]|по времени|by date|chronologically|randomly|случайно)[.! ]*',part,re.I):
            values[key]=part
        elif key=='split' and (m:=re.fullmatch(r'(\d{1,2})\s*%?\s*[/:\-]\s*(\d{1,2})\s*%?[.! ]*',part)):
            if int(m[1])+int(m[2])==100:values[key]=part
    return values


def choices(info):
    states={}
    counts={}
    for key,part,_ in replies(info):
        counts[key]=counts.get(key,0)+1
        if deferred(part):
            states[key]='deferred'
        elif _REFUSAL.search(part) or _NEGATED.search(part) and not _MISSING_VALUE.search(part):
            states.pop(key,None)
        elif _DELEGATE.search(part):
            states[key]='delegated'
        elif counts[key]>=2:
            # After one follow-up, propose an editable rule instead of
            # rephrasing the same prompt forever. Concrete answers win.
            states.setdefault(key,'unresolved')
    return states


def suggestions(info,language):
    labels=_PROPOSALS.get(language,{})
    return {k:labels[k] for k in choices(info) if k in labels}


def proposal_keys(info,terms,language):
    return [k for k,v in suggestions(info,language).items() if terms.get(k)==v]


def review_extras(info,value):
    """Remove standalone follow-up prompts masquerading as extra report stages."""
    extra=value.get('additional',[])
    if not extra or not choices(info):return
    from .task_outline import requested
    from .plan_checks import Issues
    offset=len(requested(info))+1
    removed=set()
    kept=[]
    for i,row in enumerate(extra,offset):
        if (row['role'] in ('other','report') and
                re.match(r'\s*(?:уточнить|запросить уточнени\w*|задать вопрос|ask (?:the )?(?:user|owner)|clarify|request clarification)\b',row['goal'],re.I)
                and re.search(r'ответ\w* (?:пользователя|владельца)|(?:user|owner).{0,10}(?:response|answer)',row['expected'],re.I)):
            removed.add(i)
            continue
        kept.append(row)
    if not removed:return
    for row in kept:
        if removed.intersection(row['needs']):
            issues=Issues({})
            issues.add('semantic_dependency','$.additional','Use a data-producing dependency, never a clarification as a stage.')
            issues.check()
        row['needs']=[n-sum(index<n for index in removed) for n in row['needs']]
    value['additional']=kept


def validate_question(info,question,decision,issues):
    """One decision per request. Compare repeated grouped prompts line by line."""
    def parts(text):
        for line in text.casefold().splitlines():
            line=re.sub(r'^\s*\d+[.)]\s*','',line).strip()
            if line:yield line
    def words(line):
        return set(re.findall(r'[^\W_]+',line))
    decision=decision.strip().casefold()
    if not question.strip():
        issues.add('semantic_question','$.question','Ask a complete question.')
        return
    answers=info.get('answers',[])
    if decision and any(a.get('key','').strip().casefold()==decision for a in answers):
        issues.add('semantic_repeat','$.decision','Use the answer saved for this decision.')
    history=[words(p) for a in answers for p in parts(a.get('question',''))]
    for line in parts(question):
        query=words(line)
        if (not query or re.fullmatch(r'(?:(?:завершающий |последний |final )?(?:вопрос|question)[, :.-]*)?(?:id|key|decision|field|identifier|ид|идентификатор|что-то|n/?a)[.?! ]*',line)
                or (len(query)==1 and not re.search(r'[?？؟]',line) and re.fullmatch(r'[a-zа-яё_0-9]+',line))):
            issues.add('semantic_question','$.question','Ask a complete actionable question about a missing decision. Never emit a placeholder, key or ID.')
            return
        if any(query==old or (len(query)>=4 and len(query&old)/len(query|old)>.80) for old in history):
            issues.add('semantic_repeat','$.question','Use the previous answer and ask only about unresolved decisions.')
            return
