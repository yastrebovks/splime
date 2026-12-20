"""Finite, truthful file views for model context; originals remain scoped data.

These views are deterministic samples, not model-written factual summaries.
Nothing here executes uploaded programs, workbook formulas, macros or links.
"""
import codecs
import json
from pathlib import PurePosixPath

from .artifact_preview import ArtifactPreviewError, compact_preview, file_preview


TEXT_SUFFIXES={'.txt','.md','.markdown','.json','.jsonl','.ndjson','.xml','.html','.htm',
               '.yaml','.yml','.toml','.ini','.cfg','.log','.py','.js','.ts','.css','.sql',
               '.sh','.r','.tex','.rst'}
TABLE_TYPES={'text/csv','text/tab-separated-values',
             'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
             'application/vnd.ms-excel.sheet.macroEnabled.12'}


def _json(value):return json.dumps(value,ensure_ascii=False,separators=(',',':'))


def _utf8_head(raw):
    """Decode a prefix, tolerating only an incomplete final code point."""
    return codecs.getincrementaldecoder('utf-8-sig')().decode(raw,final=False)


def _utf8_tail(raw):
    # A seek may land inside one UTF-8 code point, never beyond its first 3
    # continuation bytes. Other encoding errors remain explicit.
    offset=0
    while offset<min(3,len(raw)) and raw[offset]&0xc0==0x80:offset+=1
    return raw[offset:].decode('utf-8'),offset


def _textual(value):return not any(ord(c)<32 and c not in '\n\r\t' for c in value)


def _excerpt(stream,size,maximum_bytes):
    # JSON escaping can expand control characters and quotes. Start bounded,
    # then fit the actual transport representation rather than character count.
    sample=max(16,maximum_bytes//2)
    if size<=sample:
        raw=stream.read(sample+1)
        if len(raw)!=size:raise OSError('Stored attachment size changed')
        value=raw.decode('utf-8-sig')
        if not _textual(value):return None
        complete={'kind':'text','complete':True,'text':value,'source_bytes':size,
                  'omitted_bytes':0,'notice':'Complete UTF-8 text; the original file is unchanged.'}
        if len(_json(complete).encode())<=maximum_bytes:return complete
    head_bytes=max(1,sample//2);tail_bytes=max(1,sample-head_bytes)
    stream.seek(0);prefix=stream.read(min(size,head_bytes));head=_utf8_head(prefix)
    tail_start=max(head_bytes,size-tail_bytes);stream.seek(tail_start)
    tail,skip=_utf8_tail(stream.read(tail_bytes));tail_start+=skip
    if not _textual(head) or not _textual(tail):return None
    result={'kind':'text','complete':False,'source_bytes':size,
            'excerpts':[{'start_byte':0,'text':head},{'start_byte':tail_start,'text':tail}],
            'notice':'Only beginning and end excerpts are supplied. The middle is omitted. Do not infer full-file facts or statistics from these excerpts.'}
    while True:
        first,last=result['excerpts'];first['end_byte']=len(first['text'].encode('utf-8'))+(3 if prefix.startswith(b'\xef\xbb\xbf') else 0)
        last['start_byte']=size-len(last['text'].encode('utf-8'))
        result['omitted_bytes']=max(0,last['start_byte']-first['end_byte'])
        if len(_json(result).encode())<=maximum_bytes:return result
        if len(first['text'])+len(last['text'])<=2:return None
        if len(first['text'])>=len(last['text']):first['text']=first['text'][:max(0,len(first['text'])//2)]
        else:last['text']=last['text'][len(last['text'])//2:]


def stream_view(stream,metadata,name,maximum_bytes):
    """Return a bounded known-file view without reading a whole large file.

    ``None`` means this file needs the existing document/native adapter. A
    metadata-only view means no readable content was obtained, not an empty
    file. ``maximum_bytes`` is the encoded view budget, excluding its envelope.
    """
    kind=metadata['media_type'];suffix=PurePosixPath(name).suffix.casefold()
    if suffix in {'.csv','.tsv','.xlsx','.xlsm'} or kind in TABLE_TYPES:
        info={**metadata,'filename':name};options={'separator':'\t'} if suffix=='.tsv' or kind=='text/tab-separated-values' else {}
        try:
            stream.seek(0);preview=file_preview(stream,info,options)
            # The default workbook overview deliberately chooses no sheet when
            # there are several. For a Chat view choose one explicitly and say
            # which; every other sheet remains declared but unread.
            if preview.get('selected_sheet') is None and preview.get('workbook',{}).get('sheets'):
                sheets=preview['workbook']['sheets'];selected=next((s for s in sheets if s.get('state','visible')=='visible'),sheets[0])['name']
                stream.seek(0);preview=file_preview(stream,info,{**options,'sheet':selected})
            value=compact_preview(preview,maximum_bytes=max(1024,maximum_bytes))
        except ArtifactPreviewError as exc:
            return {'kind':'metadata_only','complete':False,'content_available':False,
                    'reason_code':exc.code,'notice':exc.public_message+' The original file is retained; no complete-file analysis was performed.'}
        value['file_context_scope']='Schema and bounded row sample of the named worksheet only. Sample nulls and types describe sampled rows, not full-file statistics.'
        # The compact engine enforces its own budget before this scope label.
        # Trim samples again with room for that explicit model-facing boundary.
        while len(_json(value).encode())>maximum_bytes and value.get('rows'):
            value['rows'].pop();value['projection']['rows_returned']=len(value['rows'])
            value['projection']['sample_rows_omitted']=max(0,preview.get('sampled_rows',0)-len(value['rows']))
        if len(_json(value).encode())>maximum_bytes:
            value=compact_preview(preview,maximum_bytes=max(1024,maximum_bytes-256))
        return value
    known_text=kind.startswith('text/') or kind in {'application/json','application/xml','application/javascript'} or suffix in TEXT_SUFFIXES
    if known_text:
        try:
            stream.seek(0);value=_excerpt(stream,metadata['bytes'],maximum_bytes)
        except UnicodeError:
            value=None
        return value or {'kind':'metadata_only','complete':False,'content_available':False,
                         'notice':'The file is not readable UTF-8 text. Original bytes are retained; do not claim to have read the content.'}
    return None


def project_extracted(text,maximum_bytes):
    """Preserve a small complete decode, otherwise name its excerpt honestly."""
    raw=text.encode('utf-8')
    if len(raw)<=maximum_bytes:return text,None
    from io import BytesIO
    value=_excerpt(BytesIO(raw),len(raw),maximum_bytes)
    if value is None:
        value={'kind':'metadata_only','complete':False,'content_available':False,
               'notice':'The extracted representation does not fit this finite file context budget. The original file is retained.'}
    value['representation']='Excerpts of decoded document text/JSON, not the original binary file and not a complete parsed document.'
    # Reserve the explicit representation label before fitting the excerpt.
    while len(_json(value).encode())>maximum_bytes and value.get('excerpts'):
        excerpt=max(value['excerpts'],key=lambda item:len(item['text']))
        if not excerpt['text']:
            value.pop('excerpts');break
        excerpt['text']=excerpt['text'][:len(excerpt['text'])//2] if excerpt['start_byte']==0 else excerpt['text'][len(excerpt['text'])//2:]
        if excerpt['start_byte']==0:excerpt['end_byte']=len(excerpt['text'].encode())
        else:excerpt['start_byte']=len(raw)-len(excerpt['text'].encode())
        value['omitted_bytes']=len(raw)-sum(len(x['text'].encode()) for x in value['excerpts'])
    if len(_json(value).encode())>maximum_bytes:
        value={'complete':False,'content_available':False,'notice':'No text fits this finite file view. Original retained.'}
    return _json(value),value
