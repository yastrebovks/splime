"""Reduce owner decisions in order. A later scoped decision replaces its predecessor."""
from dataclasses import dataclass,field
import re


@dataclass
class Facts:
    model:bool|None=None
    group:int|None=None
    duration:tuple|None=None
    formula:str=''
    undefined:bool=False
    options:bool=False
    partitions:dict=field(default_factory=dict)
    origins:dict=field(default_factory=dict)


def period(text):
    words='ноль один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать'.split()
    values={v:i for i,v in enumerate(words)}
    for i,w in enumerate('перв втор треть четвёрт пят шест седьм восьм девят десят'.split(),1):values[w+'ого']=i
    values.update({'третьего':3,'двадцать':20,'тридцать':30,'одного':1,'одни':1,'двух':2})
    values.update({v:i for i,v in enumerate('zero one two three four five six seven eight nine ten'.split())})
    for v,unit in re.findall(r'\b(\w+)\s+(дн[еяий]\w*|день|сут\w*|час\w*|минут\w*|days?|hours?|minutes?)\b',text.lower()):
        n=int(v) if v.isdecimal() and len(v)<9 else values.get(v)
        if n is not None:return n,'day' if unit.startswith(('д','сут','day')) else 'hour' if unit.startswith(('час','hour')) else 'minute'


def assignments(text):
    result={}
    for part in re.split(r'[,.;\n]|(?:\s+и\s+|\s+and\s+)(?=провер|оцени|обуч|validat|train on)',text.lower()):
        role=None
        if re.search(r'обуч|тренир|train(?:ing)? (?:on|using)',part):role='train'
        elif re.search(r'провер|оцен|валидац|evaluat|validat|test on',part):role='evaluate'
        elif re.search(r'отдельно|изолир|separate|hold.?out',part):role='holdout'
        if role:
            for key in re.findall(r'\b(?:train|test|oot)\b',part):result[key]=role
    return result


def reduce(statements):
    from .task_requirements import MODEL,RATIO,LIMIT
    f=Facts()
    for index,statement in enumerate(statements):
        for part in re.split(r'(?<=[.!?])\s+|\n',statement):
            def set_value(key,value):
                setattr(f,key,value)
                f.origins[key]=index
            if re.search(r'(?:убери|отмени|без|исключи|remove|drop|cancel).{0,28}(?:модел|обуч|model|training)|обуч\w* не нуж|не обучай|no training|do not train',part,re.I):
                set_value('model',False)
            elif re.search(MODEL,part,re.I):set_value('model',True)
            if re.search(RATIO,part,re.I):set_value('formula',part)
            if re.search(r'нулев|zero|знаменател',part,re.I):
                if re.search(r'не определ|пропуск|исключи|undefined|missing|null',part,re.I):set_value('undefined',True)
                if re.search(r'(?:подстав|замен|use|return).*(?:ноль|0|zero)',part,re.I):set_value('undefined',False)
            if re.search(r'вариант|options|alternatives',part,re.I):set_value('options',True)
            from .task_numbers import visibility
            try:rule=visibility(part)
            except ValueError:rule=None
            if rule:set_value('group',rule['minimum'])
            match=re.search(LIMIT,part,re.I)
            if not rule and match and re.search(r'групп|наблюден|исход|числ[оеа] |group|observations|samples',part,re.I):
                from .task_numbers import size
                n=size(part)
                if n is not None:set_value('group',n)
            duration=period(part)
            if duration:set_value('duration',duration)
            f.partitions.update(assignments(part))
    return f


def validate(f,req,rows,issue):
    if f.model is False and any(r.get('role')=='train' for r in rows):
        issue('split','Remove the explicitly cancelled training stage and review dependents.')
    if f.model:
        split=assignments(req.get('split',''))
        if any(split.get(k)!=v for k,v in f.partitions.items()):
            issue('split','Keep the confirmed assignment of training, evaluation and holdout data.')
        for r in rows:
            if r.get('role')=='train' and any(f.partitions.get(k) not in (None,'train') and v=='train'
                                               for k,v in assignments(r['goal']).items()):
                issue('split','Do not train on evaluation or holdout data.')
    if f.duration and f.duration!=period(req.get('horizon','')):
        issue('horizon','Keep the agreed observation length and unit.')
    if f.formula:
        formula=req.get('aggregation','')
        if re.search(r'средн\w*\s+(?:арифметическ\w+\s+)?отношен|(?:mean|average) of ratios',formula,re.I):
            issue('aggregation','Preserve the order of aggregation and division.')
        if f.undefined and (not re.search(r'не определ|пропуск|исключ|пуст|нет значения|undefined|missing|null|omit',req.get('missing','')+' '+formula,re.I)
                or re.search(r'(?:подстав|замен|верн|use|return).{0,20}(?:ноль|0|zero)',req.get('missing',''),re.I)):
            issue('missing','Preserve an undefined value. Do not substitute a numeric result.')
    if f.group is not None:
        group=req.get('group_rule','')
        if (not re.search(r'не (?:счита|показ|вычисл|рассчит)|скр|только количеств|suppress|count only|omit|do not (?:show|calculate)',group,re.I)
                or re.search(r'количество не показ|hide the count',group,re.I)):
            issue('group_rule','Keep counts and suppress the specified measure below the confirmed boundary.')
