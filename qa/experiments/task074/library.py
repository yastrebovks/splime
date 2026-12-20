"""Independent, owner-authored reference Functions for the execution check.

Each public function is registered separately, with only its own source.
"""
def audit_applications(file_ref: str, key: str) -> dict:
    import csv
    from splime_task import client
    with client.artifacts.open(file_ref,'r') as f:
        reader=csv.DictReader(f)
        if reader.fieldnames:reader.fieldnames[0]=reader.fieldnames[0].removeprefix('\ufeff')
        rows=list(reader)
    if not rows or key not in rows[0] or any(not (r.get(key) or '').strip() for r in rows):
        raise ValueError('Заполните '+key+' для каждой заявки и выберите исправленный CSV.')
    if len({r[key].strip() for r in rows})!=len(rows):
        raise ValueError('Повторяется '+key+'. Оставьте одну строку на заявку и выберите исправленный CSV.')
    missing={'client_id','applied','channel','score_a','score_b','issued','sample','principal'}-set(rows[0])
    for days in ('1','5','30'):
        missing.update({'dpd'+days,'is_matured'+days,'paid'+days}-set(rows[0]))
    if missing:
        raise ValueError('Missing columns: '+', '.join(sorted(missing)))
    n=len(rows)
    a=sum(r.get('approved')=='1' for r in rows) if 'approved' in rows[0] else None
    m=sum(r['issued']=='1' for r in rows)
    return dict(verified_file=file_ref,total=n,approved=a,issued=m,ar=a/n if a is not None else None,tr=m/a if a else None,
                undefined=[] if a else ['AR','TR'],clients=len({r['client_id'] for r in rows}),
                missing_scores={k:sum(not r[k] for r in rows) for k in ('score_a','score_b')},
                key=key,period=[min(r['applied'] for r in rows),max(r['applied'] for r in rows)])


def compare_thresholds(checked: dict, days: int, min_group: int) -> dict:
    import csv
    from splime_task import client
    if days not in (1,5,30) or type(min_group) is not int or min_group<1:
        raise ValueError('Choose 1, 5 or 30 days and a positive group size')
    d=str(days)
    with client.artifacts.open(checked['verified_file'],'r') as f:
        reader=csv.DictReader(f)
        if reader.fieldnames:reader.fieldnames[0]=reader.fieldnames[0].removeprefix('\ufeff')
        rows=list(reader)
    records=[]
    def observed(r):
        return r['issued']=='1' and r['is_matured'+d]=='1' and r['dpd'+d] in ('0','1')
    valid=list(filter(observed,rows))
    for channel in [None]+sorted({r['channel'] for r in rows}):
        pool=rows if channel is None else [r for r in rows if r['channel']==channel]
        for feature in ['score_a','score_b']:
            for threshold in (30,50,70):
                chosen=[r for r in pool if r[feature] and float(r[feature])<=threshold]
                seen=list(filter(observed,chosen))
                bad=sum(int(r['dpd'+d]) for r in seen)
                records.append(dict(scope='overall' if channel is None else 'channel',channel=channel,score=feature,threshold=threshold,days=days,
                    applications=len(pool),accepted=len(chosen),coverage=len(chosen)/len(pool),
                    bad=bad,observed=len(seen),excluded=len(chosen)-len(seen),small=len(seen)<min_group,
                    dr=bad/len(seen) if len(seen)>=min_group else None,
                    surplus=sum(int(r['paid'+d])-int(r['principal']) for r in seen)))
    path=client.artifacts.output('thresholds-'+d+'.csv')
    with open(path,'w',newline='') as out:
        writer=csv.DictWriter(out,fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    allowed=[r for r in records if r['scope']=='overall' and r['dr'] is not None and r['dr']<=.15]
    period=min(r['applied'] for r in rows)[:7]
    end=max(r['applied'] for r in rows)[:7]
    if end!=period:period+=' — '+end
    return dict(days=days,total=len(rows),bad=sum(int(r['dpd'+d]) for r in valid),observed=len(valid),
                excluded=len(rows)-len(valid),surplus=sum(int(r['paid'+d])-int(r['principal']) for r in valid),
                best=max(allowed,key=lambda r:r['coverage']) if allowed else None,
                limitation='Observed issued sample only. Rejected outcomes unknown.',minimum=min_group,
                period=period,csv=client.artifacts.publish(path),records=records,
                columns=['Канал','Скоринг','Порог, баллы','DR'+d+', %','Наблюдения','Просрочки','Принято',
                         'Заявки','Охват, %','Исключено','Surplus, ₽','Период'],
                rows=[['Все каналы' if r['scope']=='overall' else 'Канал · '+r['channel'],
                       r['score'],r['threshold'],round(100*r['dr'],3) if r['dr'] is not None else None,
                       r['observed'],r['bad'],r['accepted'],r['applications'],round(100*r['coverage'],2),
                       r['excluded'],r['surplus'],period] for r in records])


def fit_model(checked: dict, days: int) -> dict:
    import csv
    from statistics import mean,median
    from splime_task import client
    if days not in (1,5,30):
        raise ValueError('Choose an observed horizon')
    with client.artifacts.open(checked['verified_file'],'r') as f:
        reader=csv.DictReader(f)
        if reader.fieldnames:reader.fieldnames[0]=reader.fieldnames[0].removeprefix('\ufeff')
        rows=list(reader)
    d=str(days)
    features=['score_a','score_b']
    cutoff=''
    past=set()
    splits=[]
    for group in ('train','validation','test'):
        subset=[r for r in rows if r['sample']==group]
        if not subset or min(r['applied'] for r in subset)<=cutoff:
            raise ValueError('Check chronological samples and date boundaries')
        cutoff=max(r['applied'] for r in subset)
        splits.append([r for r in subset if r['client_id'] not in past and r['issued']=='1'
                       and r['is_matured'+d]=='1' and r['dpd'+d] in ('0','1')])
        past.update(r['client_id'] for r in subset)
    train,validation,test=splits
    if not all(splits):
        raise ValueError('Insufficient observed outcomes')
    y=lambda r:int(r['dpd'+d])
    base=mean(map(y,train))
    med={k:median(float(r[k]) for r in train if r[k]) for k in features}
    def bucket(r,feature,bins):
        return min(bins-1,int(float(r[feature] or med[feature])*bins/100))
    def predict(r,m):
        return m['rates'][bucket(r,m['feature'],m['bins'])]
    def loss(data,m):
        return mean((predict(r,m)-y(r))**2 for r in data)
    models=[]
    for f in features:
        for n in (1,2,4,8):
            rates=[]
            for i in range(n):
                targets=[y(r) for r in train if bucket(r,f,n)==i]
                rates.append((sum(targets)+5*base)/(len(targets)+5))
            models.append(dict(feature=f,rates=rates,bins=n))
    chosen=min(models,key=lambda m:loss(validation,m))
    return dict(days=days,parameters=chosen,imputation=med,baseline=base,
        validation_brier=loss(validation,chosen),test_brier=loss(test,chosen),
        baseline_brier=mean((base-y(r))**2 for r in test),sizes=[len(a) for a in splits],
        predictions={r['application_id']:predict(r,chosen) for r in test},
        limitation='Retrain per period. Only issued and observed. No causal estimate for declined cases.')


def plot_rates(comparison: dict) -> dict:
    rows=[r for r in comparison['records'] if r['scope']=='overall']
    title=f"DR{comparison['days']} · {comparison['period']} · все каналы"
    if any(r['dr'] is None for r in rows):
        return {'$splime_view':dict(version=1,type='table',
                    title=title+f" · прочерк означает менее {comparison['minimum']} наблюдений"),
                'data':dict(columns=['Скоринг','Порог, баллы','DR, %','Наблюдения','Просрочки'],
                    rows=[[r['score'],r['threshold'],None if r['dr'] is None else round(100*r['dr'],3),
                           r['observed'],r['bad']] for r in rows])}
    return {'$splime_view':dict(version=1,type='chart',title=title,
                x_label='Порог, баллы',y_unit='%',y_label='Доля просрочки'),
            'data':dict(kind='line',x=[30,50,70],series=[
                dict(name=key,values=[round(100*r['dr'],3) for r in rows if r['score']==key])
                for key in ['score_a','score_b']])}


def report(comparison: dict, model: dict) -> dict:
    c=comparison
    if c['days']!=model['days']:
        raise ValueError('Mismatched outcome windows')
    b=c['best']
    if b:
        conclusion=(f"Максимальный охват при DR до 15% и группе от {c['minimum']} наблюдений "
                    f"у {b['score']} ≤ {b['threshold']} баллов. Принято {b['accepted']} из {b['applications']}.")
    else:
        reason=('Недостаточно наблюдений для всех порогов.'
                if all(r['small'] for r in c['records'] if r['scope']=='overall')
                else 'Ни один порог с достаточной выборкой не даёт DR до 15%.')
        conclusion=reason+' Рекомендации нет.'
    text=(f"## {c['period']} · DR{c['days']}\n\n"
          f"Из {c['total']} заявок наблюдаемы {c['observed']}, просрочка у {c['bad']}. Исключено {c['excluded']}. "
          f"Платежи минус сумма выдачи (Surplus) — {c['surplus']} руб.\n\n"
          f"{conclusion} Для групп меньше {c['minimum']} наблюдений доля не рассчитана. "
          f"Подробности в thresholds-{c['days']}.csv.\n\n"
          f"Brier на отложенных данных ({model['sizes'][-1]}) — {model['test_brier']:.8f}, "
          f"константа — {model['baseline_brier']:.8f}. "
          "Источник — прогнозы и параметры обучения. Каждый новый период требует повторного обучения. "
          "Риск измерен только для выданных с известным исходом. Для отказов он неизвестен.")
    return {'$splime_view':dict(version=1,type='markdown',title='Итоги сравнения'),'data':text}
