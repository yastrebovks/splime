"""Portable file requirements for one immutable process version."""
import codecs
import csv
import io
from pathlib import PurePath

from .artifact_preview import ArtifactPreviewError, checked_options, xlsx_preview, XML_BYTES
from .local_python.service import PythonFailure

READ_KEYS={'header_row','encoding','sheet','separator'}


def problem(message,code='process_file_contract',**details):
    exc=PythonFailure(code,422,message)
    exc.details=details
    raise exc


def checked_contract(spec):
    if spec=={'mode':'any'}:return spec
    if (not isinstance(spec,dict) or set(spec)-{'mode','columns','options','format'} or spec.get('mode')!='table'
            or spec.get('format') not in ('delimited','workbook')):
        problem('Choose a file with any columns or a table with required fields.')
    columns=spec.get('columns')
    if (not isinstance(columns,list) or not columns or len(columns)>16384 or
            any(not isinstance(c,str) or not c.strip() or len(c)>512 or c.startswith(('media:','file://','/')) for c in columns)
            or len(set(columns))!=len(columns)):
        problem('Choose distinct, named header fields.')
    try:options=checked_options(spec.get('options'))
    except ArtifactPreviewError as exc:problem(exc.public_message)
    allowed={'header_row','sheet'} if spec['format']=='workbook' else {'header_row','separator','encoding'}
    if set(options)!=allowed or 'sheet' in options and not options['sheet'].strip():
        problem('Choose the header row and worksheet or CSV separator and encoding.')
    return spec


def table_format(info):
    ext=PurePath(info['filename']).suffix.casefold()
    if ext in ('.xlsm','.xlsx'):return 'workbook'
    if ext in ('.csv','.tsv') or info['media_type']=='text/csv':return 'delimited'
    return None


def csv_header(stream,options,filename):
    """Read through the selected record, never infer missing fields from preview columns."""
    raw=stream.read(XML_BYTES+1)
    tail=len(raw)>XML_BYTES
    options.setdefault('encoding','utf-8-sig')
    text=codecs.getincrementaldecoder(options['encoding'])().decode(raw[:XML_BYTES],final=not tail)
    if tail:text=text[:text.rfind('\n')+1]
    if 'separator' not in options:
        if filename.lower().endswith('.tsv'):options['separator']='\t'
        else:
            try:options['separator']=csv.Sniffer().sniff(text[:8192],delimiters=',;\t|').delimiter
            except csv.Error:
                if any(c in text.partition('\n')[0] for c in ';\t|'):raise
                options['separator']=','
    reader=csv.reader(io.StringIO(text,newline=''),delimiter=options['separator'],strict=True)
    return next((row for i,row in enumerate(reader) if i==options['header_row']),None)


def inspect_header(service,ref,options,expected=None,*,scope=None):
    scope=scope or ('owner',service.store.owner_id)
    info=service.media.metadata(ref,scope)
    filename=info['filename']
    kind=table_format(info)
    def unknown():
        problem(filename+' — unable to verify the table header. Check the file, worksheet, header row and separator.',
                'process_header_unverified',filename=filename)
    if not kind or expected and kind!=expected:unknown()
    try:
        opts=checked_options({'header_row':0,**{k:v for k,v in options.items() if k in READ_KEYS}})
        with service.media.opened(ref,scope) as (stream,_):
            if kind=='workbook':
                data=xlsx_preview(stream,opts,header_only=True)
                if not data.get('selected_sheet'):unknown()
                opts['sheet']=data['selected_sheet']
                names=data['header']
            else:
                names=csv_header(stream,opts,filename)
    except (csv.Error,UnicodeError,ArtifactPreviewError,LookupError):
        unknown()
    if not names or any(v is None or not str(v).strip() for v in names):unknown()
    names=list(map(str,names))
    if len(names)!=len(set(names)):unknown()
    return filename,dict(mode='table',columns=names,format=kind,options=opts)


def compare(filename,columns,actual):
    available=set(actual)
    missing=[name for name in columns if name not in available]
    if missing:
        problem(filename+' — missing columns: '+', '.join(missing)+'. Replace the file and try again.',
                'process_columns_missing',filename=filename,columns=missing)


def validate_files(service,fields,values):
    for field in fields:
        key=field['id']
        contract=field.get('file_contract')
        if not contract or key not in values:continue
        checked_contract(contract)
        ref=values[key]
        if not isinstance(ref,str) or not ref.startswith('media:'):problem('Choose a file for '+field['label']+'.')
        if contract['mode']=='any':
            service.media.resolve(ref,('owner',service.store.owner_id))
            continue
        filename,actual=inspect_header(service,ref,contract['options'],contract['format'])
        compare(filename,contract['columns'],actual['columns'])


def preserve_contracts(before,after):
    current={f['id']:f for f in after if isinstance(f,dict) and isinstance(f.get('id'),str)}
    for field in before:
        if not isinstance(field,dict):continue
        prior=field.get('file_contract')
        if not isinstance(prior,dict) or prior.get('mode')!='table' or not isinstance(field.get('id'),str) or field['id'] not in current:continue
        spec=checked_contract(current[field['id']].get('file_contract'))
        if (spec['mode']!='table' or spec['format']!=prior['format'] or spec['options']!=prior['options']
                or not set(prior['columns'])<=set(spec['columns'])):
            problem('Keep the agreed header fields and reading settings for this input. Use a new input for a different format.')


def file_choice(service,ref,attachment,requested,prior):
    if prior and prior['mode']=='table':
        if requested is not None and requested not in ({'mode':'table'},prior):problem('Keep the agreed required fields.')
        return prior
    if requested is None and prior:return prior
    if requested=={'mode':'any'}:return requested
    info=service.media.metadata(ref,('owner',service.store.owner_id))
    if requested is None and not table_format(info):return {'mode':'any'}
    if requested is not None and (not isinstance(requested,dict) or requested.get('mode')!='table' or set(requested)-{'mode','columns','options'}):
        problem('Choose the file requirements before saving.')
    requested=requested or {}
    opts=requested.get('options',{})
    if not isinstance(opts,dict) or set(opts)-READ_KEYS:problem('Select table reading settings.')
    opts={**attachment.get('source',{}).get('options',{}),**opts}
    filename,spec=inspect_header(service,ref,opts)
    if 'columns' in requested:
        spec['columns']=checked_contract({**spec,'columns':requested['columns']})['columns']
    return checked_contract(spec)
