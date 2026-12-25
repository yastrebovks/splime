"""Reconstruct the editable description from a verified Studio graph.

The stored graph owns the ports, literal values, step order and exact operations.
Narrative history can only supply labels for a matching computation.
"""
from copy import deepcopy

from .database import encode


# Only whole result descriptions can be a misplaced type. Protocol keys,
# bindings, named columns, values inside sentences and user text are untouched.
_TYPES = ('text', 'string', 'json_text', 'json', 'integer', 'number', 'boolean', 'object', 'array', 'table', 'file', 'image', 'audio')
_LABELS = {
    'ru': ('Текст', 'Текстовая строка', 'Текст в формате JSON', 'Данные в формате JSON', 'Целое число', 'Число',
           'Логическое значение', 'Структурированные данные', 'Список значений', 'Таблица', 'Файл', 'Изображение', 'Аудиозапись', 'Результат операции'),
    'en': ('Text', 'String', 'JSON text', 'JSON data', 'Integer', 'Number',
           'Boolean', 'Structured data', 'List of values', 'Table', 'File', 'Image', 'Audio', 'Operation result'),
    'de': ('Text', 'Zeichenfolge', 'JSON-Text', 'JSON-Daten', 'Ganzzahl', 'Zahl',
           'Wahrheitswert', 'Strukturierte Daten', 'Liste von Werten', 'Tabelle', 'Datei', 'Bild', 'Audioaufnahme', 'Ergebnis der Aktion'),
    'fr': ('Texte', 'Chaîne de caractères', 'Texte JSON', 'Données JSON', 'Entier', 'Nombre',
           'Booléen', 'Données structurées', 'Liste de valeurs', 'Tableau', 'Fichier', 'Image', 'Audio', 'Résultat de l’opération'),
    'es': ('Texto', 'Cadena de texto', 'Texto JSON', 'Datos JSON', 'Número entero', 'Número',
           'Valor lógico', 'Datos estructurados', 'Lista de valores', 'Tabla', 'Archivo', 'Imagen', 'Audio', 'Resultado de la operación'),
    'it': ('Testo', 'Stringa di testo', 'Testo JSON', 'Dati JSON', 'Numero intero', 'Numero',
           'Valore booleano', 'Dati strutturati', 'Elenco di valori', 'Tabella', 'File', 'Immagine', 'Audio', 'Risultato dell’operazione'),
    'pt': ('Texto', 'Cadeia de texto', 'Texto JSON', 'Dados JSON', 'Número inteiro', 'Número',
           'Valor lógico', 'Dados estruturados', 'Lista de valores', 'Tabela', 'Ficheiro', 'Imagem', 'Áudio', 'Resultado da operação'),
    'uk': ('Текст', 'Текстовий рядок', 'Текст у форматі JSON', 'Дані у форматі JSON', 'Ціле число', 'Число',
           'Логічне значення', 'Структуровані дані', 'Список значень', 'Таблиця', 'Файл', 'Зображення', 'Аудіозапис', 'Результат операції'),
    'zh': ('文本', '字符串', 'JSON 文本', 'JSON 数据', '整数', '数字',
           '布尔值', '结构化数据', '值列表', '表格', '文件', '图片', '音频', '操作结果'),
    'ja': ('テキスト', '文字列', 'JSON テキスト', 'JSON データ', '整数', '数値',
           '真偽値', '構造化データ', '値のリスト', '表', 'ファイル', '画像', '音声', '処理結果'),
}
_OUTPUTS = {key:dict(zip((*_TYPES,'result'), values, strict=True)) for key, values in _LABELS.items()}


def display_result(value, language, protected=()):
    if not isinstance(value, str) or language not in _OUTPUTS:
        return value
    keys = [part.strip() for part in value.split(',')]
    if not keys or any(k not in _TYPES or k in protected for k in keys):
        return value
    return ', '.join(_OUTPUTS[language][key] for key in keys)


def dependencies(bindings):
    return list(dict.fromkeys(v['step']['id'] for v in bindings.values() if 'step' in v))


def same_operation(left, right):
    return bool(left and right and left.get('version') is not None and all(
        left.get(key)==right.get(key) for key in ('kind','entity','task','profile','version')))


def describe(plan, choices, prior, language):
    """Recover labels only, never transfer historical bindings or authorization."""
    old = {row['id']:row for row in prior.get('plan',{}).get('steps',())}
    for row in plan['steps']:
        if 'depends' in row:
            continue
        sid = row['id']
        choice = choices.get(sid,{})
        previous = old.get(sid)
        links = dependencies(row['bindings'])
        row['depends'] = links
        if (previous and same_operation(prior.get('choices',{}).get(sid), choice)
                and encode(row['bindings'])==encode(previous.get('bindings',{}))
                and set(previous.get('depends',links))==set(links)
                and previous.get('role',row.get('role'))==row.get('role',previous.get('role'))
                and not (previous['goal']==choice.get('name') and 'depends' not in previous)):
            for key in ('goal','expected','role','capability','purpose','period','units'):
                if key in previous:
                    row[key] = previous[key]
            row['depends'] = deepcopy(previous.get('depends',links))
        elif choice and row['goal']==choice.get('name'):
            # A new or changed Studio operation has no verified chat description.
            # Use the output schema, not a comma-separated list of port IDs.
            types = list(dict.fromkeys(v for k,v in choice.get('outputs',{}).items()
                                      if k!='json_text' and v in _TYPES))
            labels = _OUTPUTS.get(language,_OUTPUTS['en'])
            row['expected'] = ', '.join(labels[key] for key in types) or labels['result']


def recover(task):
    """Repair old projections only on an explicit edit, including retry/undo."""
    if 'studio_revision' not in task or not task.get('plan'):
        return
    plan = task['plan']
    if all('depends' in row for row in plan['steps']):
        return
    prior = (task.get('history') or [{}])[-1]
    baseline = task.get('pending_review')
    linked = (baseline and baseline.get('edition')==task['edition']
              and encode(baseline.get('plan'))==encode(plan))
    describe(plan,task.get('choices',{}),prior,(task.get('dialogue') or {}).get('response_language'))
    if linked:
        baseline['plan'] = deepcopy(plan)


def helper_instruction(row, plan):
    """One format for first selection and later changes to a generated prompt."""
    text = row['goal']
    if row.get('expected'):
        text += '\n'+row['expected']
        if row.get('role')=='report':
            for source in plan['steps']:
                if source['id'] in row.get('depends',[]) and source.get('role')!='prepare':
                    part = source['expected']
                    if len(text)+len(part)+1<=2000:
                        text += '\n'+part
    return text


def helper_sources(task):
    """Prove generation by exact value, identity and wiring, even for old drafts."""
    kinds = {}
    for row in task['plan']['steps']:
        sid = row['id']
        bound = row['bindings'].get('task',{})
        if not isinstance(bound.get('value'),str):
            continue
        choice = task.get('choices',{}).get(sid) or task.get('pending_choices',{}).get(sid)
        for snapshot in (task,*reversed(task.get('history',[]))):
            prior = snapshot.get('choices',{}).get(sid)
            if not prior:
                continue
            if choice is None:
                if prior.get('key')!=row.get('recommendation') or not prior.get('key'):
                    break
                choice = prior
            if choice.get('kind')!='text' or not same_operation(choice,prior):
                break
            stage = next((r for r in snapshot['plan']['steps'] if r['id']==sid),None)
            if not stage or encode(stage['bindings'])!=encode(row['bindings']):
                break
            kinds[sid] = 'custom'
            if helper_instruction(stage,snapshot['plan'])==bound['value']:
                kinds[sid] = 'generated'
                break
    return kinds


def update_helpers(context, plan):
    """Only derive a new text input from owner-reviewable descriptions."""
    from .plan_checks import Issues
    if not context.get('helper_sources') or not context.get('outline'):
        return
    issues = Issues(plan)
    previous = context['previous_plan']
    before = {r['id']:r for r in previous['steps']}
    for row in plan['steps']:
        sid = row['id']
        kind = context['helper_sources'].get(sid)
        if not kind or sid not in before:
            continue
        old = before[sid]
        new = helper_instruction(row,plan)
        if new==helper_instruction(old,previous):
            continue
        if row.get('recommendation')!=old.get('recommendation'):
            continue
        if kind!='generated':
            issues.add('semantic_custom_instruction','$.steps.'+sid,
                       'A manually supplied instruction needs owner review in Studio.',stage=sid)
            continue
        from .task_handoff import needs_storage
        if len(new)>2000 or needs_storage(new):
            issues.add('semantic_text_capability','$.steps.'+sid,
                       'Keep the text step short and text-only. Saving files requires a separate operation.',stage=sid)
            continue
        row['bindings']['task']={'value':new}
    issues.check()
