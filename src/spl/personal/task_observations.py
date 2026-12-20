"""Read only the observations named by the owner within this conversation."""
import re
from .local_python.service import PythonFailure
from .task_measurements import matches,named_method


def number(value,lang):
    s=str(int(value)) if isinstance(value,float) and value.is_integer() else str(value)
    return s.replace('.',',') if lang in ('ru','de','fr','es') else s


# No generated prose or saved stage titles are interpolated into historical facts.
LABELS={
 'ru':('Запуск','Нет доступного результата по этому запросу.','Число наблюдений','Применённое значение','Медиана','Расчёт не завершён'),
 'en':('Run','No accessible result matches this question.','Observations','Applied value','Median','Calculation incomplete'),
 'de':('Durchlauf','Kein passendes Ergebnis verfügbar.','Beobachtungen','Verwendeter Wert','Median','Berechnung unvollständig'),
 'fr':('Exécution','Aucun résultat correspondant disponible.','Observations','Valeur appliquée','Médiane','Calcul incomplet'),
 'es':('Ejecución','No hay resultados disponibles para esta consulta.','Observaciones','Valor aplicado','Mediana','Cálculo incompleto'),
 'it':('Esecuzione','Nessun risultato disponibile.','Osservazioni','Valore applicato','Mediana','Calcolo incompleto'),
 'pt':('Execução','Nenhum resultado disponível.','Observações','Valor aplicado','Mediana','Cálculo incompleto'),
 'uk':('Запуск','Немає відповідного результату.','Кількість спостережень','Застосоване значення','Медіана','Обчислення не завершено'),
 'zh':('运行','没有匹配的结果。','观测数','应用值','中位数','计算未完成'),
 'ja':('実行','該当する結果がありません。','観測数','適用値','中央値','計算未完了')}
METHODS={lang:dict(zip(('mean','variance','pvariance','stdev'),names)) for lang,names in {
 'ru':('Среднее','Выборочная дисперсия','Дисперсия с делением на N','Стандартное отклонение'),
 'en':('Mean','Sample variance','Population variance','Standard deviation'),
 'fr':('Moyenne','Variance empirique corrigée','Variance de la population','Écart type'),
 'de':('Mittelwert','Stichprobenvarianz','Populationsvarianz','Standardabweichung'),
 'es':('Media','Varianza muestral','Varianza poblacional','Desviación estándar'),
 'it':('Media','Varianza campionaria','Varianza della popolazione','Deviazione standard'),
 'pt':('Média','Variância amostral','Variância populacional','Desvio padrão'),
 'uk':('Середнє','Вибіркова дисперсія','Дисперсія сукупності','Стандартне відхилення'),
 'zh':('均值','样本方差','总体方差','标准差'),'ja':('平均値','不偏分散','母分散','標準偏差')}.items()}
HIDDEN={'en':'Hidden','ru':'Показатель скрыт','de':'Ausgeblendet','fr':'Masqué','es':'Oculto',
        'it':'Nascosto','pt':'Oculto','uk':'Приховано','zh':'已隐藏','ja':'非表示'}
ORDINALS=(r'перв\w*|first|erst\w*|premi\w*|primer\w*',r'втор\w*|second\w*|zweit\w*|deuxième|segund\w*',
          r'трет\w*|third|dritt\w*|troisième|tercer\w*',r'четв[её]рт\w*|fourth',r'пят\w*|fifth')
RUN=r'(?:запуск\w*|расч[её]т\w*|попыт\w*|прогон\w*|runs?|attempts?|execution|durchlauf|exécution|ejecución)'


def comparison(text):
    """Resolve both references or neither. Never degrade a comparison to latest."""
    if re.search(r'\b(?:первых двух|первые два|first two|ersten zwei|deux premi\w*|dos primer\w*)\b',text,re.I):
        return [1,2]
    if re.search(r'\b(?:последних двух|последние два|last two|latest two|letzten zwei|deux derni\w*|dos últim\w*)\b',text,re.I):
        return [-2,-1]
    ordinal='|'.join(ORDINALS)
    token=r'(?:'+ordinal+r'|последн\w*|last|latest|\d+(?:-м|-й|st|nd|rd|th)?)'
    pair=re.search(r'\b(?:'+RUN+r'\s+)?[№#]?('+token+r')\b(?:\s+'+RUN+r')?\s+(?:и|с|and|with|vs\.?|und|et|y)\s+(?:'+RUN+r'\s+)?[№#]?('+token+r')\b',text,re.I)
    anchored=pair and (re.search(r'\b'+RUN+r'\b',pair[0],re.I)
                        or re.match(r'\s+(?:успешн\w*\s+|successful\s+)?'+RUN+r'\b',text[pair.end():],re.I))
    if anchored:
        if (re.search(token+r'\s*,\s*$',text[:pair.start()],re.I)
                or re.match(r'\s*(?:,|и\b|and\b)\s*'+token,text[pair.end():],re.I)):
            return []
        def index(s):
            digits=re.match(r'\d+',s)
            if digits:return int(digits[0])
            return next((i for i,p in enumerate(ORDINALS,1) if re.fullmatch(p,s,re.I)),-1)
        return [index(s) for s in pair.groups()]
    if re.search(r'\b(?:сравн\w*|compare|vergleich\w*|comparer|comparar)\b',text,re.I) and re.search(r'\b(?:запуск(?:и|ов|ах|ами)|расч[её]т(?:ы|ов|ах|ами)|runs|attempts|executions)\b',text,re.I):
        return []
    return None


def query(item,text):
    """Normalize a model reference against the owner's citation, never a supplied run ID."""
    proposed=item.get('fact',{})
    at=None
    fuzzy=False
    successful=bool(re.search(r'успешн\w*|successful\w*|erfolgreich\w*|réussi\w*|exitos\w*',text,re.I))
    pair=comparison(text)
    compare=pair is not None
    if compare and (not pair or 0 in pair):fuzzy=True
    if re.search(r'предпоследн\w*|penultimate|second.to.last|vorletzt\w*|avant-derni\w*|penúltim\w*',text,re.I):at=-2
    elif re.search(r'последн\w*|last|latest|dernier\w*|letzt\w*|últim\w*',text,re.I):at=-1
    for n,pattern in enumerate(ORDINALS,1):
        if re.search(r'\b(?:'+pattern+r')\s+(?:успешн\w*\s+|successful\s+)?'+RUN,text,re.I):at=n
    number=re.search(r'\b'+RUN+r'\s*(?:№|#)?\s*(\d+)\b|\b(\d+)(?:-м|-й|st|nd|rd|th)?\s+'+RUN,text,re.I)
    if number:at=int(number[1] or number[2])
    version=re.search(r'\b(?:верси\w*|version|versión|v)\s*№?\s*(\d+)',text,re.I)
    version=int(version[1]) if version else None
    if not at and not version and not compare and re.search(r'\b(?:предыдущ\w*|позапрош\w*|\w+надцат\w*|шест\w*|седьм\w*|восьм\w*|девят\w*|десят\w*|previous|earlier|sixth|seventh|eighth|ninth|tenth)\s+'+RUN,text,re.I):fuzzy=True
    if at==0 or proposed.get('version') and str(version)!=proposed['version']:fuzzy=True
    hint=proposed.get('run')
    if hint and hint not in ('latest','last') and not at and not compare:fuzzy=True
    prop=proposed.get('property','value')
    if re.search(r'сколько\s+(?:было\s+)?(?:наблюдени|строк|запис|элемент)|числ\w* наблюден|количеств\w* (?:запис|наблюден)|how many|sample size|number of (?:rows|observations)|wie viele|combien|cuánt\w*',text,re.I):prop='count'
    elif re.search(r'минимум|порог|лимит|услови\w* использ|minimum|threshold|limit|mínimo',text,re.I):prop='parameter'
    method=named_method(text)
    field=item.get('field')
    if field and not matches(field,text):field=''
    return dict(property=prop,at=at,version=version,successful=successful,compare=compare,pair=pair,ambiguous=fuzzy,
                target=item.get('target'),method=method or item.get('method'),field=field,filters=item.get('filters',[]))


def reference_list(service,ctx,q):
    turn=ctx['interpret']
    refs=turn.get('run_refs',[])
    if turn.get('run_count',0)>len(refs):
        if not ctx.get('conversation_id'):return []
        task=service.chats._read(ctx['conversation_id']).get('task',{})
        if task.get('id')!=turn.get('task') or len(task.get('runs',[]))!=turn['run_count']:return []
        refs=[dict(id=r['id'],number=i+1,version=r.get('version'),process_id=r.get('process_id')) for i,r in enumerate(task['runs'])]
    # A numbered run is absolute within this chat. Version is an additional
    # constraint, never permission to renumber history and select a neighbour.
    if q['version'] is not None and q['at'] is None:
        refs=[r for r in refs if r.get('version')==q['version']]
    if q['successful']:
        if len(refs)>32:return []
        def ok(ref):
            run=service.processes.run(ref['id'])
            return run['state']=='succeeded' and run.get('end_confirmed')
        refs=[r for r in refs if ok(r)]
    if q['compare']:
        indices=q.get('pair') or []
        if q['ambiguous'] or q['version'] is not None or any(not n or abs(n)>len(refs) for n in indices):return []
        selected=[refs[n-1 if n>0 else n] for n in indices]
        return selected if len({r['number'] for r in selected})==2 else []
    if q['version'] and not q['at'] and len(refs)!=1:return []
    at=q['at'] or -1
    if abs(at)>len(refs):return []
    selected=refs[at-1 if at>0 else at]
    if q['version'] is not None and selected.get('version')!=q['version']:return []
    return [selected]


def matching_scope(text,q,scope):
    terms=scope.get('all',[])
    if q['filters'] and any(not matches(t['value'],text) for t in q['filters']):return False
    explicit=set(re.findall(r'(?<!\w)[A-Z](?!\w)',text))
    groups=re.findall(r'\b(?:групп[а-я]*|канал[а-я]*|group|groupe|grupo|gruppe)\s+[«"“]?([\w.-]+)',text,re.I)
    explicit.update(s.rstrip('.') for s in groups)
    if re.search(r'\b(?:всех|всем|all|overall)\b',text,re.I) and terms:return False
    if q['filters']:
        if {tuple(t[k] for k in ('field','operator','value')) for t in q['filters']}!={
            (t['field'],'eq' if t['operator']=='in' else t['operator'],v) for t in terms
            for v in (t['value'] if t['operator']=='in' else [t['value']])}:return False
    if not explicit:return True
    values={v for t in terms for v in (t['value'] if t['operator']=='in' else [t['value']])}
    negative=bool(re.search(r'кроме|исключая|except|excluding',text,re.I))
    return explicit==values and all(t['operator'] in (('ne',) if negative else ('eq','in')) for t in terms)


def read(service,ctx,item,text,lang):
    q=item.get('query') or query(item,text)
    ru=lang=='ru'
    label_name,unavailable,count_name,used,median,incomplete=LABELS[lang]
    target=q['target']
    method=q['method']
    if q['ambiguous']:return unavailable,[]
    if not ctx['interpret'].get('run_refs') and not method and re.search(r'скры|показ|hidden|hide|display',text,re.I):
        return None,[]
    try:selected=reference_list(service,ctx,q)
    except PythonFailure as exc:
        if exc.status not in (403,404,410):raise
        return unavailable,[]
    if not selected:return unavailable,[]
    found=[]
    messages=[]
    for ref in selected:
        try:run=service.processes.run(ref['id'])
        except PythonFailure as exc:
            if exc.status not in (403,404,410):raise
            return unavailable,[]
        snapshot=run['snapshot']
        if (run['id']!=ref['id'] or snapshot.get('process_id')!=ref.get('process_id') or
                snapshot.get('process_version',ref.get('version'))!=ref.get('version')):return unavailable,[]
        label=label_name+' '+str(ref['number'])
        if not run.get('end_confirmed') or run['state']!='succeeded':
            status={'cancelled':'остановлен','failed':'ошибка','running':'выполняется'}.get(run['state'],'не завершён') if ru else incomplete
            messages.append(label+' · '+status+('. Нового результата нет.' if ru else '.'))
            continue
        graph=snapshot.get('expanded_graph',snapshot['graph'])
        context=graph.get('task_context',{})
        outputs=context.get('policy',{}).get('outputs',{})
        steps={s['id']:s for s in run['steps'] if s['state'] in ('succeeded','reused') and s.get('end_confirmed')
               and not s.get('hidden') and s.get('visible') is not False}
        if q['property']=='parameter':
            from .task_changes import addresses
            params=context.get('parameters',[])
            names=addresses(text,params)
            candidates=[p for p in params if (not names or p['id'] in names) and (not target or target in (p['scope'],p['id']))]
            if len(candidates)!=1:return unavailable,[]
            p=candidates[0]
            consumers=[b for b in p.get('consumers',[]) if b.get('part','value')=='value']
            if not consumers:return unavailable,[]
            for b in consumers:
                sid,k=b['step'],b['input']
                step=steps.get(sid,{})
                if (snapshot.get('effective_parameters',{}).get(sid,{}).get(k)!=p['value']
                        or step.get('actual_input',{}).get(k)!=p['value']
                        or step.get('function_arguments',step.get('actual_input',{})).get(k)!=p['value']):return unavailable,[]
            messages.append(label+' · '+used+' — '+number(p['value'],lang)+'.')
            found.append(dict(run=ref['id'],stage=p['scope'],port=p['id'],property='parameter',value=p['value'],verified=True))
            continue
        if q['property']=='status':
            messages.append(label+' · '+{'ru':'завершён','en':'completed','de':'abgeschlossen','es':'completada',
                    'fr':'terminée','it':'completata','pt':'concluída','zh':'完成','ja':'完了','uk':'завершено'}[lang])
            found.append(dict(run=ref['id'],stage='',port='state',value=run['state'],verified=True))
            continue
        ids=[k for k in outputs if k in steps and steps[k].get('verified_output')]
        if method:ids=[k for k in ids if outputs[k].get('method')==method]
        names=[name for name in context.get('policy',{}).get('fields',[]) if matches(name,text)]
        if q['field']:names.append(q['field'])
        if names:ids=[k for k in ids if set(names).issubset(outputs[k].get('fields',[]))]
        ids=[k for k in ids if matching_scope(text,q,outputs[k].get('selection',{}))]
        if method or target in outputs or q['property']=='count' or names:
            if target in outputs:ids=[k for k in ids if k==target]
            elif target and any(target==s.get('id') for s in ctx.get('outline',{}).get('stages',[])):return unavailable,[]
            if len(ids)!=1:return unavailable,[]
            key=ids[0]
            guard=outputs[key]
            if method and not names and re.search(r'(?<!\w)[a-zA-Z_]+\d+\b',text):return unavailable,[]
            record=steps[key]
            proof=record['verified_output']
            if [proof.get('field')]!=guard['fields'] or proof.get('method')!=guard.get('method'):return unavailable,[]
            scope=guard.get('selection')
            if scope:
                from .validation import digest
                evidence=record.get('selection_proof',{})
                if evidence.get('count')!=proof.get('count') or evidence.get('selection')!=digest(scope):return unavailable,[]
            if record.get('hidden') or record.get('visible') is False or type(record.get('result')) not in (float,int):return unavailable,[]
            counting=q['property']=='count'
            value=proof.get('count') if counting else record['result']
            if type(value) not in (float,int):return unavailable,[]
            from .task_selection import label as scope_label
            name=median if proof['method']=='median' else METHODS[lang].get(proof['method'])
            if not name:return unavailable,[]
            if counting:name=count_name
            title=' · '.join(x for x in (label,name,proof['field'],scope_label(scope) if scope else '') if x)
            messages.append(title+' — '+number(value,lang)+'.')
            found.append(dict(run=ref['id'],stage=key,port='result',value=value,property=q['property'],verified=True))
            continue
        if re.search(r'скры|не показ|hidden|hide|not shown',text,re.I):
            rules=[p for p in context.get('parameters',[]) if p.get('effect')=='suppress' and p.get('unit')=='count']
            for p in rules:
                step=steps.get(p['scope'],{})
                result=step.get('result')
                if not isinstance(result,dict) or not isinstance(result.get('data'),dict):continue
                data=result['data']
                rows=[row for row in data.get('rows',[])[:500] if isinstance(row,list) and len(row)>2
                      and type(row[1]) is int and isinstance(row[0],str) and matches(row[0],text)]
                if len(rows)!=1 or p.get('selector'):continue
                row=rows[0]
                if row[1]>=p['value'] or None not in row[2:]:continue
                messages.append(label+' · '+row[0]+' — '+(f'{row[1]} наблюдений, меньше необходимого минимума {p["value"]}. Показатель скрыт.' if ru else
                    f'{HIDDEN[lang]} · {count_name} {row[1]} < {p["value"]}.'))
                found.append(dict(run=ref['id'],stage=p['scope'],port='result',count=row[1],minimum=p['value']))
                break
            else:return unavailable,[]
            continue
        numeric=[(key,r) for key,r in steps.items() if key==target and key not in outputs and not q['filters']
                 and type(r.get('result')) in (int,float) and matching_scope(text,q,{})]
        if len(numeric)==1:
            key,r=numeric[0]
            messages.append(label+' · '+number(r['result'],lang))
            found.append(dict(run=ref['id'],stage=key,port='result',value=r['result'],verified=False))
        else:messages.append(unavailable)
    return ' '.join(messages),found

