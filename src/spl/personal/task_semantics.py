"""Typed data flow and grounded rendering of high-risk operations."""
import math
import re

from .plan_checks import Issues
from .task_facts import reduce
from .task_requirements import stated
from .task_numbers import parse


def formats(text):
    return set(re.findall(r'\b(?:pdf|xlsx?|docx?|csv|pptx?|html|rtf|json|tsv|xml|png|jpe?g|svg|zip|txt)\b',text.casefold()))


def sample(preview):
    values={}
    for i,col in enumerate(preview.get('columns',[])):
        if re.search(r'(^|_)(id|key|uuid)($|_)',col['name'],re.I):continue
        nums=[r[i] for r in preview.get('rows',[]) if len(r)>i and type(r[i]) in (int,float)
              and abs(r[i])<=2**53-1 and math.isfinite(r[i])]
        if len(set(nums))>1:values[col['name']]=[min(nums),max(nums)]
    return values


def operands(terms):
    text=terms.get('aggregation','')
    matches=[(m.start(),col) for cols in terms.get('columns',{}).values() for col in cols
             if (m:=re.search(r'(?:сумм\w*|sum(?: of)?)\s*[(\x60 ]*'+re.escape(col)+r'(?!\w)',text,re.I))]
    return [k for _,k in sorted(set(matches))] if re.search(r'дел[её]|/|divid|ratio',text,re.I) else []


def scale(text):
    match=re.search(r'(?<![\w.])(?:от\s*|from\s*)?(-?\d+(?:[.,]\d+)?)\s*(?:…|\.{2,3}|до|to|[–—-])\s*(-?\d+(?:[.,]\d+)?)(?!\w)',text,re.I)
    if match:
        try:return [parse(n) for n in match.groups()]
        except ValueError:return []


def separates(interval,ranges):
    return bool(interval and ranges and all(interval[0]<high and interval[1]>=low and high>low for low,high in ranges))


def evidence(info,terms):
    statements=[info['goal'],*[v['text'] for v in info['answers']],*info['corrections']]
    facts=reduce(statements)
    fields=[k for cols in terms.get('columns',{}).values() for k in cols]
    pair=operands(terms)
    ranges={k:v for item in info['inputs'] for k,v in item.get('ranges',{}).items() if k in fields}
    targets=[]
    filters={}
    binary=[]
    groups=[]
    features=[]
    coverage=[]
    for statement in statements:
        for phrase in re.split(r'(?<=[.!?])\s+|\n',statement):
            if (re.search(r'\b(?:все[хм]?|кажд\w*|all|every)\s+\w+',phrase,re.I)
                    and re.search(r'сохран|остав|включ|учит|охват|не исключ|keep|retain|include|знаменател|среди|denominator|among',phrase,re.I)):
                coverage.append(phrase)
        for clause in re.split(r'[.!?;\n]',statement):
            for k in fields:
                if not stated(clause,k):continue
                if re.search(r'бинар|целев|target|binary',clause,re.I):targets.append(k)
                if re.search(r'бинар|binary',clause,re.I):binary.append(k)
                match=re.search(r'(?<!\w)'+re.escape(k)+r'\s*={1,2}\s*([01])(?!\w|[.,]\d)',clause,re.I)
                if match and re.search(r'бери|выбер|включ|только|отбер|include|use|only|filter|select',clause,re.I):
                    filters[k]=int(match[1])
                if re.search(r'(?:\bпо|by|per)\s+(?:всем значениям\s+|[а-яё]+ам\s+)?'+re.escape(k)+r'\b',clause,re.I):groups.append(k)
                if re.search(r'сравн|сопостав|compar|предиктор|признак|feature',clause,re.I):features.append(k)
    unique=lambda items:list(dict.fromkeys(items))
    groups=unique(k for k in groups if k not in targets+pair)
    features=unique(k for k in features if k not in groups+pair+targets)
    policies=dict(fields=fields,targets=unique(targets),features=features,groups=groups,split=facts.partitions,
                  source='owner',ranges=ranges,range_source='sample' if ranges else 'unknown')
    from .task_handoff import exclude_superseded
    if exclude_superseded(statements):policies['exclude_superseded']=True
    if source_only(statements):policies['source_only']=True
    if fields and coverage:policies['preserve_population']=True
    policies.update(binary=unique(binary),filters=filters)
    policies['sources']=[{k:v for k,v in item.items() if k in ('field','sheet','version','ranges')} for item in info['inputs']]
    policies['answers']=[a['id'] for a in info['answers'] if a.get('id')]
    if len(pair)==2:
        policies['ratio']=dict(numerator=pair[0],denominator=pair[1],order='sum_then_divide',
                               zero='undefined' if facts.undefined or re.search('пуст|undefined',terms.get('missing',''),re.I) else 'unresolved',
                               as_of=terms['aggregation'],groups=groups)
    if facts.options and re.search(r'порог|отсеч|threshold|cut.?off',' '.join(statements),re.I):
        fixed=next((scale(t) for t in reversed(statements) if re.search(r'порог|threshold|отсеч|cut.?off',t,re.I) and scale(t)),None)
        policies['thresholds']=dict(method='fixed' if fixed else 'empirical_quartiles',origin='owner' if fixed else 'proposal',
                                    verify_on_read=True,scale='original',interval=fixed)
    return policies


def contradictions(row,terms,policy):
    text=row['goal']+' '+row['expected']
    if row.get('role')=='prepare':
        for k in policy.get('binary',[]):
            if k not in policy.get('filters',{}) and re.search(r'(?<!\w)'+re.escape(k)+r'\s*(?:={1,2}|равен|is)\s*[01]\b',text,re.I):
                yield 'unrequested_class_filter'
    applies=not policy.get('ratio_stage') or row.get('id')==policy.get('ratio_stage') or row.get('role')!='compute'
    if applies and (ratio:=policy.get('ratio')):
        n,d=ratio['numerator'],ratio['denominator']
        if stated(text,n) and stated(text,d):
            if re.search(re.escape(d)+r'.{0,36}(?:/|дел[иеё]|divid).{0,32}'+re.escape(n),text,re.I):
                yield 'ratio_order'
        if re.search(r'средн\w+ (?:значение )?отношен|(?:mean|average) of ratios',text,re.I):yield 'ratio_order'
        if ratio['zero']=='undefined':
            if (re.search(r'(?:нул\w*|zero)\s+(?:сумм\w*\s+|sum of )?(?:'+re.escape(n)+r'|числител\w*|numerator)(?!\w)',text,re.I) or re.search(r'(?:'+re.escape(n)+r'|числител\w*|numerator)\s*(?:=|is|равен)\s*(?:0|нул\w*|zero)',text,re.I)):
                yield 'zero_operand'
            # A different named zero case needs grounding, even when a correct formula is nearby.
            supplied=re.findall(r'(?:нулев\w* сумм\w*|zero sum of)\s+([\w]+)',terms.get('missing',''),re.I)
            for word in re.findall(r'(?:нулев\w* сумм\w*|zero sum of)\s+([\w]+)',text,re.I):
                if supplied and word.lower() not in {d.lower(),*(w.lower() for w in supplied)}:yield 'zero_operand'
            if re.search(r'(?:исключ\w*|отброс\w*|discard|drop)[^.]{0,38}(?:нул|zero)|(?:замен\w*|подстав\w*|return|use)\s+(?:нул\w*|zero|0)\b',text,re.I):
                yield 'zero_policy'
    if policy.get('thresholds') and re.search(r'порог|отсеч|threshold|cut.off',text,re.I):
        interval=scale(text)
        if interval is not None and interval!=policy['thresholds']['interval']:
            measured=[policy['ranges'][k] for k in policy['features'] if k in policy['ranges']]
            if not separates(interval,measured):yield 'unsupported_scale'
            elif policy['range_source']!='complete':yield 'unverified_scale'


def inspect(plan,policy):
    terms=plan.get('requirements',{})
    kinds={}
    issues=[]
    if plan.get('title'):
        for code in contradictions({'goal':plan['title'],'expected':''},terms,policy):issues.append(('title',code))
    for row in plan['steps']:
        sid=row['id']
        guard=policy.get('outputs',{}).get(sid)
        if guard and (guard['inputs']!=row.get('depends',[]) or
                      any(row[k]!=guard[k] for k in ('goal','expected'))):issues.append((sid,'changed_output'))
        if guard and guard.get('method'):
            from .task_measurements import named_method
            declared=terms.get('columns',{}).get(guard['file'],[])
            if 'selection' in guard:
                from .task_selection import valid,label
                scope=guard['selection']
                if (not valid(scope) or any(t['field'] not in declared for t in scope['all'])
                        or label(scope) not in row['expected']):issues.append((sid,'changed_selection'))
            if (row.get('role')!='compute' or named_method(row['expected'])!=guard['method'] or
                    len(guard['inputs'])!=1 or kinds.get(guard['inputs'][0])!='records' or
                    any(k not in declared or not stated(row['expected'],k) for k in guard['fields'])):
                issues.append((sid,'changed_operand'))
            if guard.get('destination') and not any(r['id']==guard['destination'] and sid in r.get('depends',[]) for r in plan['steps']):
                issues.append((sid,'missing_destination'))
        for code in contradictions(row,terms,policy):issues.append((sid,code))
        role=row.get('role')
        deps=[kinds.get(k) for k in row.get('depends',[])]
        if 'depends' in row and policy.get('fields'):
            if role=='train' and 'records' not in deps:issues.append((sid,'training_input'))
            if role=='evaluate' and ('model' not in deps or 'records' not in deps):issues.append((sid,'evaluation_inputs'))
        kinds[sid]={'prepare':'records','compute':'aggregate','compare':'comparison','train':'model',
                    'evaluate':'evaluation','report':'report','chart':'chart'}.get(role,'other')
    return list(dict.fromkeys(issues))


def verify(plan,policy):
    issues=Issues(plan)
    if set(policy.get('outputs',{}))-{s['id'] for s in plan['steps']}:
        issues.add('semantic_output','$.steps','Keep every requested output.')
    for sid,code in inspect(plan,policy):
        issues.add('semantic_'+code,'$.steps.'+sid,'Use the confirmed operands, original scale and appropriate input types.')
    issues.check()


def project(plan,info,lang):
    """The controller owns references and high-risk descriptions, never model-reported measurements."""
    terms=plan['requirements']
    policy=evidence(info,terms)
    from .task_extract import ground_terminal
    ground_terminal(plan,info,policy,lang)
    from .task_clarifications import proposal_keys
    proposed=proposal_keys(info,terms,lang)
    if proposed:policy['proposed_terms']=proposed
    rows=plan['steps']
    def owner(role):
        candidates=[r for r in rows if r.get('role')==role]
        if len(candidates)==1:return candidates[0]['id']
        scoped=[r for r in candidates if r.get('capability')==role]
        if role=='compute' and not scoped and policy.get('ratio'):
            scoped=[r for r in candidates if all(stated(r['expected'],k) for k in operands(terms))]
        if len(scoped)==1:return scoped[0]['id']
    aggregate_id=owner('compute')
    if policy.get('ratio') and aggregate_id:policy['ratio_stage']=aggregate_id
    repairs=inspect(plan,policy)
    ru=lang=='ru'
    requests=' '.join([info['goal'],*[a['text'] for a in info['answers']],*info['corrections']])
    group=', '.join(policy['groups'])
    features=', '.join(policy['features'])
    targets=', '.join(policy['targets'])
    rows=plan['steps']
    prior={}
    group_scope=next((p['scope'] for p in info.get('parameters',[]) if p['id']=='group_rule'),aggregate_id)
    revision=bool(info.get('stages'))
    def say(russian,english):return russian if ru else english
    for row in rows:
        role=row.get('role')
        sid=row['id']
        if group_scope and terms.get('group_rule'):
            refs=[k for k in row.get('condition_refs',[]) if k!='group_rule']
            if sid==group_scope:refs.append('group_rule')
            if refs:row['condition_refs']=refs
            else:row.pop('condition_refs',None)
        if revision:continue
        problems={code for stage,code in repairs if stage==sid}
        if 'depends' in row and not row['bindings']:
            # Only use an unambiguous earlier producer. Never guess between parallel sources.
            before=rows[:rows.index(row)]
            if policy['fields'] and not row['depends'] and role in ('compare','chart'):
                available=[s['id'] for s in before if s.get('role')=='compute']
                if len(available)==1:row['depends']=available
                elif not available and role=='compare' and owner('prepare') in prior.values():row['depends']=[owner('prepare')]
            if (not policy['fields'] and role=='report' and len(info['inputs'])==1 and row['depends']
                    and re.search(r'сводк|протокол|резюме|саммари|пересказ|суммар|summary|minutes|summariz|briefing',requests,re.I)):
                original=owner('prepare')
                if original and original in prior.values() and original not in row['depends']:
                    row['depends'].append(original)
        if lang in ('en','ru') and policy['fields'] and 'depends' in row:
            source=owner('prepare') if owner('prepare') in prior.values() else None
            aggregate=aggregate_id if aggregate_id in prior.values() else None
            train=owner('train') if owner('train') in prior.values() else None
            if policy.get('preserve_population') and not row['bindings']:
                if role=='prepare':
                    row.update(goal=say('Проверить данные и сохранить все записи','Check the data and retain every record'),
                               expected=say('Проверить поля, пропуски и наблюдаемость. Отбор выполняется отдельно для каждого результата. Неизвестные значения не заменять нулём.',
                                            'Check fields, missing values and observability. Select eligible rows per result. Keep unknown values distinct from zero.'))
                elif role=='compute' and source and not row['depends']:row['depends']=[source]
                if role=='compute' and terms.get('aggregation') and not policy.get('ratio'):
                    row['expected']=terms['aggregation'][:384]
            elif role=='prepare' and not row['bindings'] and ('unrequested_class_filter' in problems or
                    policy['binary'] and features and terms.get('population') and not info.get('stages')):
                labels=', '.join(dict.fromkeys([*policy['targets'],*policy['features']]))
                tests=', '.join(f'{k} = {v}' for k,v in policy['filters'].items())
                keep=', '.join(k for k in policy['binary'] if k not in policy['filters'])
                result=say('Наблюдения с известными значениями ','Observations with known ')+labels+'.'
                if tests:result+=' '+tests+'.'
                if keep:result+=say(f' Сохраняем оба класса {keep}.',f' Keep both classes of {keep}.')
                row.update(goal=say('Подготовить наблюдения для сравнения','Prepare observations for comparison'),expected=result)
            if role=='compare' and features and not row['bindings'] and row.get('capability')=='compare':
                if len(policy['features'])>=2 and not all(stated(row['goal'],k) for k in policy['features']):
                    row['goal']=say('Сопоставить показатели ','Compare ')+features[:180]
            if role=='report' and not row['bindings'] and not info.get('stages'):
                if formats(row['expected']+' '+row['goal'])-formats(requests):
                    row.update(goal=say('Подготовить итоговый отчёт','Prepare the final report'),
                               expected=say('Сводка результатов и выводы по выбранным этапам.','Results and conclusions for the selected stages.'))
                    repairs.append((sid,'unsupported_format'))
            if policy.get('thresholds') and row.get('capability') and not row['bindings'] and not info.get('stages'):
                if row.get('capability')=='compare' and features and group and targets:
                    row.update(goal=say('Сравнить показатели','Compare measures'),
                               expected=say(f'{features} по {targets} в целом и в разрезе {group}.',f'{features} by {targets}, overall and by {group}.'))
                if role=='chart' and group and targets:
                    row.update(goal=say('Построить график по группам','Plot groups'),expected=say(f'Сравнение {targets} по {group}.',f'{targets} by {group}.'))
            if role=='chart' and sid==owner('chart') and aggregate and policy.get('thresholds') and not row['bindings']:
                row['depends']=[aggregate]
            if role=='train' and source:
                row['depends']=[source]
                if 'split' in proposed:
                    # An owner request to include all rows in analysis does not
                    # put independent evaluation rows in the training set.
                    for field in ('goal','expected'):
                        row[field]=re.sub(
                            r'\b(?:на всех|используя все)\s+(?:заявк\w*|данны\w*|запис\w*|наблюдени\w*|строк\w*)\b|'
                            r'\b(?:on|using)\s+all (?:rows|records|observations|data)\b',
                            say('на обучающей части данных','on the training partition'),row[field],flags=re.I)
            if role=='evaluate' and train and source:
                row['depends']=[train,source]
            if role in ('train','evaluate') and policy['split'] and source:
                by_role=lambda kind:', '.join(k.upper() if kind=='holdout' else k for k,v in policy['split'].items() if v==kind)
                fit,check,hold=(by_role(k) for k in ('train','evaluate','holdout'))
                if fit and check and terms.get('split') and policy.get('preserve_population'):
                    row['expected']=terms['split'][:384]
                elif fit and check and hold:
                    if role=='train':
                        row.update(goal=say('Обучить одну отдельную модель на ','Train one separate model on ')+fit,
                                   expected=say('Новая модель по исходным наблюдениям с признаками и целевой переменной.','A new model fitted on individual records with features and a target.'))
                    else:
                        row.update(goal=say('Проверить новую модель на ','Evaluate the new model on ')+check,
                                   expected=say(f'Метрики на {check} и отдельная оценка на {hold} без дообучения.',f'Metrics on {check} and separate evaluation on {hold} without refitting.'))
            if policy.get('ratio') and policy['ratio']['zero']=='undefined':
                n,d=operands(terms)
                if role=='compute' and sid==aggregate_id and not row['bindings']:
                    if source:row['depends']=[source]
                    row.update(goal=say('Рассчитать отношение сумм по группам и в целом','Calculate the ratio of sums overall and by group'),
                               expected=say(f'Сумма {n} / сумма {d}. При нулевом знаменателе нет значения, при положительном знаменателе сумма в числителе 0 даёт 0 %.',
                                            f'Sum of {n} / sum of {d}. Undefined for a zero denominator. With a positive denominator a numerator of 0 gives 0 %.'))
                    if re.search('дат[уе] выгрузки|export date',terms['aggregation'],re.I):
                        row['expected']=say('На дату выгрузки. ','As of export. ')+row['expected']
                    if group and targets and policy.get('thresholds'):
                        row['expected']+=say(f' Таблица по {group} с количеством и долей {targets}.',f' Table by {group} with counts and rates for {targets}.')
                    if re.search(r'\bCSV\b',requests,re.I):row['expected']+=say(' Выгрузка CSV.',' CSV export.')
                    old=next((r for r in info.get('stages',[]) if r.get('id')==sid),None)
                    if old and not problems and re.search('причин|reason',old['expected'],re.I):
                        row['expected']=old['expected']
                    elif re.search(r'(?:почему|причин|reason|why)',requests,re.I) and not source:
                        row['expected']+=say(' Число исключений по причинам.',' Exclusion counts by reason.')
                elif problems.intersection({'ratio_order','zero_operand','zero_policy'}):
                    if role=='report':row['goal']=say('Подготовить отчёт','Prepare report')
                    row['expected']=terms['aggregation']+' '+terms['missing'].split('.')[0]+'.'
            if opts:=policy.get('thresholds'):
                if role=='compare' and (row.get('capability')=='options' or not row.get('capability') and (scale(row['goal']) or re.search('порог|отсеч|threshold|cut.off',row['goal'],re.I))):
                    if opts['method']=='fixed':
                        lo,hi=opts['interval']
                        row.update(goal=say('Сравнить заданные пороги','Compare specified thresholds'),
                                   expected=say(f'Проверим при чтении, разделяют ли пороги {lo}…{hi} наблюдения. Сохраним исходную шкалу.',f'Check whether {lo}…{hi} separates observations at read time. Preserve original scale.'))
                    elif opts['method']=='empirical_quartiles':
                        row.update(goal=say('Сравнить пороги на исходной шкале','Compare thresholds on the original scale'),
                                   expected=say('При чтении проверим диапазон каждого признака. Сравним квартильные пороги, разделяющие наблюдения, без автоматического выбора.',
                                                'Check each range when reading. Compare quartiles that split observations without automatically choosing a threshold.'))
                if role=='compare' and row.get('capability')=='options' and group and policy.get('preserve_population'):
                    row['goal']=say('Сравнить пороги по ','Compare thresholds by ')+group[:160]
                    if opts['method']=='empirical_quartiles':
                        row['expected']=say('Рассчитать варианты по квартилям каждой группы и сравнить их по согласованным показателям.',
                                            'Derive alternatives from each group’s quartiles and compare them using the agreed measures.')
                    population=terms.get('population','')
                    for clause in re.split(r'(?<=[.!?])\s+',population):
                        if re.search(r'дол[яюие]|знаменател|share|denominator',clause,re.I):
                            row['expected']=(row['expected']+' '+clause)[:384]
                if role=='compare' and aggregate and source and not row['bindings'] and not info.get('stages'):
                    row['depends']=[aggregate,source]
            if role=='report' and sid==owner('report') and not row['bindings'] and not info.get('stages') and ('train' in prior or 'compare' in prior):
                row['depends']=list(dict.fromkeys(s['id'] for s in rows[:rows.index(row)] if s.get('role') in ('compute','compare','evaluate','chart')))
        if role not in ('train','compute','prepare') or sid==owner(role):prior[role]=sid
    if any(k=='title' for k,_ in repairs):plan['title']=rows[0]['goal'][:90]
    terms['deliverables']=list(dict.fromkeys(r['expected'] for r in rows))
    policy['stages']={s['id']:dict(inputs=s.get('depends',[]),operation=s.get('capability',s.get('role')),facts=policy['answers']) for s in rows}
    verify(plan,policy)
    return policy,repairs


def grounded_slots(agents,run,value):
    """Localize only text that can reach the owner. Keep raw model output in its trace."""
    from .task_outline import proposal
    from copy import deepcopy
    value=deepcopy(value)
    info=run['chat_context']['outline']
    from .task_clarifications import review_extras
    review_extras(info,value)
    plan=proposal(run,value)['arguments']
    _,repairs=project(plan,info,run['dialogue']['response_language'])
    for sid,reason in repairs:agents._event(run['id'],'plan_grounded',stage=sid,reason=reason)
    value['title']=plan['title']
    for row in plan['steps']:
        if key:=row.get('capability'):
            value[key].update(goal=row['goal'],expected=row['expected'])
    return value



_MARKER=re.compile(
    r'\b(?P<verb>без|убрать|удалить|исключить|не добавлять|without|remove|omit|exclude|'
    r'с|добавить|добавлять|поставить|вставить|пометить|with|add|insert|include)\s+'
    r'(?:(?:отдельн\w*|отличительн\w*|специальн\w*|a|the|separate)\s+)?'
    r'(?:(?:маркер\w*|символ\w*|знак\w*|метк\w*|marker|symbol|prefix|tag)\s+)?'
    r'[«“„"\x27‘]\s*([^\w\s]{1,4}?)\s*[»”"\x27’]',re.I)


def source_only(statements):
    """Layout defaults never imply permission to complete missing source facts."""
    only=False
    for text in statements:
        for clause in re.split(r'[.!?;\n]',text):
            if re.search(r'дословн|не придумыва|без отсебятин|только (?:из|по) (?:текст|файл|источник)|'
                         r'original (?:words|wording)|verbatim|do not invent|only (?:from|use) (?:the )?source',clause,re.I):
                only=True
            elif re.search(r'\b(?:предложи|придумай|suggest|propose)\b.{0,55}'
                           r'(?:исполнител|ответственн|срок|дедлайн|owner|assignee|deadline|due date)',clause,re.I):
                only=False
    return only


def assumes_facts(text):
    """Detect affirmative imputation, allowing explicit absence and unknown markers."""
    for clause in re.split(r'[.!?;\n]',text):
        if not re.search(r'\b(?:owners?|assignees?|deadlines?|due dates?|amounts?|исполнител\w*|'
                         r'ответственн\w*|срок\w*|дат[аыу]|сумм\w*|дедлайн\w*)\b',clause,re.I):continue
        if re.search(r'\b(?:unknown|unassigned|not specified|not recorded|не указан\w*|неизвест\w*)\b',clause,re.I):continue
        if re.search(r'(?<!not )(?<!never )(?<!without )(?<!не )\b(?:assign|impute|invent|guess|fill in|set|use|apply|'
                     r'использова\w*|назнач\w*|подстав\w*|придум\w*|заполн\w*)\b',clause,re.I) and re.search(
                     r'\b(?:default\w*|missing|assumed|guessed|estimated|по умолчанию|отсутствующ\w*|'
                     r'недостающ\w*|пропущенн\w*|предполагаем\w*)\b',clause,re.I):
            return True
    return False


def wording(plan,policy):
    """Specific high-confidence contradictions. Never infer an arbitrary editing policy."""
    issues={}
    for row in plan['steps']:
        sid=row['id']
        text=row['goal']+' '+row['expected']
        if any(re.search(r'\w[‐‑-]$|\w…$',row[k].rstrip()) for k in ('goal','expected')):
            issues[sid]='An instruction ends mid-word. Finish both sentences without losing any constraints.'
        if policy.get('source_only') and any(assumes_facts(row[k]) for k in ('goal','expected')):
            issues[sid]='Preserve source facts. Leave missing information unknown. Do not substitute assumed values.'
        remove=set()
        add=set()
        for match in _MARKER.finditer(text):
            verb=match['verb'].casefold()
            negative=verb in {'без','убрать','удалить','исключить','не добавлять','without','remove','omit','exclude'}
            (remove if negative else add).add(match[2])
        if remove & add:
            issues[sid]='Conflicting instructions for the same output marker. Apply the latest decision in both the goal and result.'
        split=plan.get('requirements',{}).get('split','')
        if (policy.get('split') or re.search(r'\b(?:sample|holdout|test_set)\b',str(split),re.I)) and re.search(
                r'(?<!не )(?<!no )(?<!not )\b(?:случайн\w*|random(?:ized|ly)?)\s+(?:дел\w*|разб\w*|разд\w*|split|partition|\d+\s*[/:%])',text,re.I):
            issues[sid]='Use the confirmed existing partition for training and evaluation. Do not introduce a second random split.'
    return issues


def verify_wording(plan,policy):
    errors=Issues(plan)
    for sid,detail in wording(plan,policy).items():
        errors.add('semantic_contradiction','$.steps.'+sid,detail)
    errors.check()
