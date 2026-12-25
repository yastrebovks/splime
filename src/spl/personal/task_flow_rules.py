"""Check explicit record selections against the realized dependency graph.

The semantic reviewer handles free prose. Here only named cohorts and literal
output marks are evidence, never inferred contents of files or model output.
"""
import re

from .plan_checks import Issues
from .task_projection import dependencies

_QUOTED = re.compile(r'["«“‘`]([^"»”’`\n]{1,64})["»”’`]')
_STATUS = re.compile(r'\b(?:статус\w*|метк\w*|категори\w*|status|label(?:ed|led)?|category|Kategorie|Kennzeichnung)\b'
                     r'\s*(?:(?:is|ist|равен)\b|[:=])?\s*(?:["«“‘`]([^"»”’`\n]{1,64})["»”’`]|([\w][\w.-]{0,62}))',re.I)
_DROP = re.compile(r'\b(?:удал\w*|убра\w*|убер\w*|убир\w*|исключ\w*|выкин\w*|отброс\w*|отфильтров\w*|'
                   r'пропуст\w*|discard\w*|remove\w*|drop\w*|omit\w*|delete\w*|exclude\w*|skip\w*|'
                   r'entfern\w*|lösch\w*|ausschließen)\b',re.I)
_KEEP = re.compile(r'\b(?:добав\w*|помест\w*|перен\w*|перемест\w*|верн\w*|остав\w*|включ\w*|сохран\w*|'
                   r'покаж\w*|показ\w*|постав\w*|отобраз\w*|вывед\w*|вывест\w*|помет\w*|'
                   r'include\w*|keep\w*|retain\w*|restore\w*|add\w*|append\w*|move\w*|place\w*|show\w*|'
                   r'behalt\w*|verschieb\w*|hinzufügen|anzeigen)\b',re.I)
_RECORD = re.compile(r'\b(?:строк\w*|пункт\w*|дел[аоу]?|запис\w*|задач\w*|элемент\w*|объект\w*|'
                     r'заказ\w*|заяв\w*|продукт\w*|событи\w*|rows?|lines?|items?|entries|records?|'
                     r'orders?|tasks?|tickets?|events?|zeilen?|einträge|datensätze)\b',re.I)
_MARK = re.compile(r'\b(?:префикс\w*|маркер\w*|метк\w*|знак\w*|символ\w*|слово|надпись|'
                   r'prefix\w*|marker\w*|tag\w*|sign\w*|word|symbol\w*|präfix\w*)\b',re.I)
_NEG = re.compile(r'\b(?:не|никогда не|не надо|не нужно|не следует|перестать|not|never|without|don.t|nicht)\s*$',re.I)
_BADGE = re.compile(r'\[[^\[\]\n]{1,12}\]')
_UNIVERSAL = re.compile(r'\b(?:кажд\w+|люб\w+|все|every|all|each|jede\w*|alle)\b',re.I)


def _badges(text):
    return _BADGE.findall(text) if re.search(r'помет|отмет|маркер|mark|prefix|kennzeich',text,re.I) else []


def selection_change(text):
    return bool((_STATUS.search(text) or _RECORD.search(text)) and
                (_KEEP.search(text) or _DROP.search(text)))


def _key(text):
    return text.casefold().strip(' .,:;!?')


def _actions(text, label):
    """Associate the nearest action with an exact label, not a substring."""
    literal = re.compile(r'(?<!\w)'+re.escape(label)+r'(?!\w)',re.I)
    for clause in re.split(r'[;\n]|[.!?]\s+',text):
        for token in literal.finditer(clause):
            left = clause[:token.start()]
            right = clause[token.end():]
            ops = [(m,kind) for kind,pattern in (('drop',_DROP),('keep',_KEEP))
                   for m in pattern.finditer(clause)]
            if not ops:
                continue
            # Prefer a verb governing the noun phrase. A following verb is
            # also possible ("records with status A should be retained").
            preceding = [(m,k) for m,k in ops if m.end()<=token.start()]
            following = [(m,k) for m,k in ops if m.start()>=token.end()]
            if not preceding and not following:
                continue
            m,kind = max(preceding,key=lambda p:p[0].end()) if preceding else min(following,key=lambda p:p[0].start())
            span = left[m.end():] if preceding else right[:m.start()]
            if len(span)>125:
                continue
            if (_MARK.search(span) and not _RECORD.search(span)
                    or re.search(r'\b(?:дубл\w*|повтор\w*|duplicates?|duplikate)\b',span,re.I)):
                continue
            if _NEG.search(clause[:m.start()]):
                kind = 'keep' if kind=='drop' else 'drop'
            yield kind


def selection_targets(changes):
    if not changes:
        return {}
    latest=changes[-1]
    if not selection_change(latest):
        return {}
    # Only action-bearing, explicitly identified classes in the new turn
    # supersede previous choices. Keep independent decisions in the evidence.
    labels={_key(m[1] or m[2]) for m in _STATUS.finditer(latest)}
    if _RECORD.search(latest):
        labels.update(_key(m[1]) for m in _QUOTED.finditer(latest) if not _BADGE.search(m[1]))
    targets={}
    for label in sorted(labels):
        if not label or not re.search(r'\w',label):
            continue
        actions=set(_actions(latest,label))
        if len(actions)==1:
            targets[label]=actions.pop()
    return targets


def remaining_clauses(text, changes, latest):
    # An explicit format exception supersedes an old all-records format.
    badges=_badges(latest)
    parts=re.split(r'[,;]\s+|(?<=[.!?])\s+',text)
    for change in changes:
        opposite='drop' if change['required']=='keep' else 'keep'
        label=change['category']
        keep=[]
        for part in parts:
            if badges and _UNIVERSAL.search(part) and any(b not in badges for b in _BADGE.findall(part)):
                continue
            if label in part.casefold():
                if opposite in _actions(part,label):
                    continue
                if keep and (_DROP if opposite=='drop' else _KEEP).search(keep[-1]):
                    keep.pop()
                    continue
            keep.append(part)
        parts=keep
    return '; '.join(parts)


def revisions(info):
    """Keep the original text intact for review, isolate obsolete decisions for planning."""
    targets=selection_targets(info.get('corrections',[]))
    changes=[]
    for row in info.get('stages',()):
        for label,wanted in targets.items():
            opposite='drop' if wanted=='keep' else 'keep'
            fields=[k for k in ('goal','expected') if opposite in _actions(row.get(k,''),label)]
            if fields:
                changes.append(dict(stage=row['id'],fields=fields,category=label,required=wanted))
    return changes


def verify_flow(plan, info):
    """Reject the loss of an explicitly requested class on every input path."""
    targets=selection_targets(info.get('corrections',[]))
    if not targets:
        return
    rows=plan['steps']
    problems=Issues(plan)
    for label,wanted in targets.items():
        lost={}
        includes=[]
        excludes=[]
        consumed=set()
        for row in rows:
            sid=row['id']
            path='$.steps.'+sid
            bindings=row.get('bindings',{})
            parents=list(dict.fromkeys([*row.get('depends',[]),*dependencies(bindings)]))
            consumed.update(parents)
            direct=any('field' in v for v in bindings.values())
            blocked=bool(parents) and not direct and all(lost.get(key) for key in parents)
            actions=set(_actions(row['goal']+'\n'+row['expected'],label))
            if 'drop' in actions:
                excludes.append(sid)
            if 'keep' in actions:
                includes.append(sid)
                if wanted=='keep' and (blocked or 'drop' in actions):
                    problems.add('semantic_discard',path,
                        'Required items are discarded here or on every input path. Replace the earlier exclusion and keep these items available to the consumer.',
                        stage=sid,source=next((lost.get(key) for key in parents if lost.get(key)),sid))
            lost[sid]=sid if 'drop' in actions else lost[parents[0]] if blocked else None
        terminals=set(lost)-consumed
        missing=terminals and all(lost[sid] for sid in terminals)
        if wanted=='keep' and excludes and (not includes or (missing and not problems.count)):
            sid=excludes[-1]
            problems.add('semantic_discard','$.steps.'+sid,
                         'The latest owner correction requires these items. Replace the obsolete filter and specify the revised outcome.',stage=sid,source=sid)
        if wanted=='drop' and includes and (not excludes or includes[-1] in terminals):
            sid=includes[-1]
            problems.add('semantic_selection_conflict','$.steps.'+sid,
                         'The latest owner correction excludes these items. Remove the obsolete inclusion.',stage=sid)
        if wanted=='keep' and includes:
            final=includes[-1]
            if lost.get(final):
                continue
            # An instruction to mark a cohort needs the literal mark in the result.
            latest=info['corrections'][-1]
            badges=_badges(latest)
            if badges and any(not any(b in row['goal'] or b in row['expected'] for row in rows) for b in badges):
                problems.add('semantic_selection_conflict','$.steps.'+final,
                             'Retain the exact requested output marker for this category.',stage=final)
    problems.check()
