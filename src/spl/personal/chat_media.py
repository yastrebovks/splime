"""Scoped Chat file inputs, materialized only for an explicit model attempt.

Uploads remain immutable data. Documents become complete bounded data, while
transport adapters describe which original media parts the chosen setup can
receive. Finite context views are explicit and never claim to be complete.
No document program or uploaded code runs.
"""
import base64
from copy import deepcopy
import json

from .local_python.service import PythonFailure
from .validation import INPUT_BYTES
from .workload_limits import current as workload_limits

FILE_BYTES=16<<20


def fail(message):
    raise PythonFailure('chat_attachment_too_large',413,message)


def _text(raw):
    try:value=raw.decode('utf-8-sig')
    except UnicodeDecodeError:return None
    # Binary containers can happen to be valid UTF-8. Never substitute lossy
    # decoded bytes, control sequences or a partial preview for the original.
    return value if not any(ord(c)<32 and c not in '\n\r\t' for c in value) else None


def _document(service,raw,name,kind,max_bytes,target,prepare_document):
    """Prepare complete data once, retaining its conversion provenance."""
    if kind=='application/pdf' or kind.startswith('image/') and target is not None and target.get('native_images') is False:
        if prepare_document is None:
            return None,{'warnings':['Text recognition is not available for this attachment.']}
        try:
            prepared=prepare_document(raw,name,kind,max_bytes=max_bytes)
        except PythonFailure as exc:
            if exc.code not in {'chat_ocr_unavailable','chat_document_preparation_unavailable'}:raise
            return None,{'warnings':[exc.public_message],'unavailable_code':exc.code}
        if prepared is None:return None,{}
        if not isinstance(prepared,dict) or not isinstance(prepared.get('text'),str) or not isinstance(prepared.get('receipt',{}),dict):
            raise PythonFailure('chat_document_invalid',422,'The attachment could not be prepared completely. The uploaded file is kept.')
        return prepared['text'],deepcopy(prepared.get('receipt',{}))
    if kind.startswith(('image/','audio/','video/')):return None,{}
    from .chat_documents import document_text
    text=document_text(raw,name,kind,max_bytes=max_bytes)
    if text is not None:return text,{'format':'office','warnings':[]}
    text=_text(raw)
    return text,{'format':'text','warnings':[]} if text is not None else {}


def _projection_receipt(view):
    """Store omission provenance, never another copy of file data in history."""
    receipt={key:deepcopy(view[key]) for key in ('kind','complete','read_scope','source_bytes','omitted_bytes','content_available','reason_code','selected_sheet') if key in view}
    receipt.setdefault('complete',False)
    if isinstance(view.get('projection'),dict):
        receipt.update({key:deepcopy(view['projection'][key]) for key in ('rows_returned','sample_rows_omitted','columns_omitted','sheets_omitted','maximum_bytes') if key in view['projection']})
    if view.get('excerpts'):
        receipt['excerpts']=[{key:item[key] for key in ('start_byte','end_byte') if key in item} for item in view['excerpts']]
    return receipt


def materialize(service,messages,scope,*,target=None,receipts=None,prepared=None,prepare_document=None,aborted=None,file_context_bytes=None):
    """Convert authorized refs into actual native image/file or complete text.

    Saved messages/snapshots contain refs, not base64 copies of uploaded files.
    Scope is checked again at every explicit attempt, including linked retries.

    ``prepared`` is an optional cache belonging to this one explicit attempt.
    Repeated context measurements reuse extraction but recheck ref authority
    and immutable bytes. It must never be shared across chats or requests.
    ``receipts`` describes prepared input, without document text or data URLs.
    Inclusion is distinct from dispatch and from runtime/provider acceptance.

    ``file_context_bytes`` opts into a finite aggregate file-view budget. The
    original refs remain in saved history and every projected input envelope;
    file samples/excerpts carry explicit omissions rather than fabricated
    whole-file summaries. Native images retain the exact existing adapter.
    """
    from .chat_attachments import checked_target,native_part,PROTOCOL
    target=checked_target(target)
    if aborted and aborted():raise PythonFailure('request_cancelled',409,'The attachment request was cancelled. The uploaded files are kept.')
    result=[];encoded_bytes=0;current_receipts=[]
    max_bytes=workload_limits(service)['request_bytes']//2
    bounded_files=file_context_bytes is not None
    if bounded_files and (type(file_context_bytes) is not int or file_context_bytes<1024):
        raise PythonFailure('chat_file_context_budget',422,'The file context budget must be at least 1 KiB. The uploaded files are kept.')
    count=0
    if bounded_files:
        for message in messages:
            for ref in message.get('attachments',[]):
                info=service.media.resolve(ref,scope);kind=info['media_type']
                # Native media has its own byte/context accounting. It needs
                # no 1 KiB text sample reservation for each image or sound.
                if kind.startswith(('image/','audio/','video/')):
                    part,_=native_part(b'',kind,'','',target)
                    if part is not None:continue
                count+=1
    file_budget=min(max_bytes,file_context_bytes) if bounded_files else None
    # A finite view needs room to identify the file and to state its omissions.
    # Refuse an impossible envelope explicitly, never omit a selected file.
    if bounded_files and count and file_budget<count*1024:
        raise PythonFailure('chat_file_context_budget',413,'These files need more room for their context overviews. Send fewer attachments in one turn; every original file is kept.')
    per_file=min(65536,file_budget//max(1,count)) if bounded_files else None
    for message_index,message in enumerate(messages):
        if aborted and aborted():raise PythonFailure('request_cancelled',409,'The attachment request was cancelled. The uploaded files are kept.')
        row={k:deepcopy(v) for k,v in message.items() if k not in {'attachments','attachment_metadata'}}
        refs=message.get('attachments',[])
        if refs:
            content=row.get('content','')
            parts=[{'type':'text','text':content}] if isinstance(content,str) else deepcopy(content)
            metadata=message.get('attachment_metadata',{})
            for index,ref in enumerate(refs,1):
                if aborted and aborted():raise PythonFailure('request_cancelled',409,'The attachment request was cancelled. The uploaded files are kept.')
                name=metadata.get(ref,{}).get('filename') or 'Attachment '+str(index)
                view=None;raw=None;direct=None
                with service.media.opened(ref,scope) as (stream,obj):
                    kind=obj['media_type']
                    key=(tuple(scope),ref,obj.get('sha256'),name,kind,max_bytes,per_file,
                         json.dumps(target,sort_keys=True))
                    cached=prepared is not None and key in prepared
                    if bounded_files and not cached:
                        from pathlib import PurePosixPath
                        # Preserve complete small Office documents, including
                        # every sheet and exact saved cell values. Sampling is
                        # needed only when complete data cannot fit this view.
                        if PurePosixPath(name).suffix.casefold() in {'.xlsx','.docx'} and obj['bytes']<=min(FILE_BYTES,128<<10):
                            raw=stream.read(FILE_BYTES+1)
                            try:
                                complete,provenance=_document(service,raw,name,kind,max(1024,per_file-512),target,prepare_document)
                                if complete is not None:direct=(complete,provenance)
                            except PythonFailure as exc:
                                if exc.code!='chat_attachment_too_large':raise
                        if direct is None:
                            from .chat_file_context import stream_view
                            stream.seek(0);view=stream_view(stream,obj,name,max(1024,per_file-512))
                    if view is None and direct is None and not cached:
                        if obj['bytes']>FILE_BYTES:
                            if not bounded_files:fail('The attachment exceeds the 16 MiB model input limit. The uploaded file is kept; choose a smaller file for this attempt.')
                            # Native images must not silently lose their pixels.
                            if kind.startswith('image/') and (target or {}).get('native_images') is not False:
                                fail('The image exceeds the 16 MiB native input limit. Its original is kept; choose a smaller image for this attempt.')
                            view={'kind':'metadata_only','complete':False,'content_available':False,
                                  'notice':'This file exceeds the bounded decoder input limit. The original is retained; its content was not read. Use an approved Function to read it in bounded sections.'}
                        else:
                            stream.seek(0);raw=stream.read(FILE_BYTES+1)
                if raw is not None and len(raw)!=obj['bytes']:raise PythonFailure('media_missing',409,'The stored attachment changed. Select the file again.')
                kind=obj['media_type']
                # The cache contains only bounded extracted text and its
                # receipt; originals are opened and checked for every use.
                if cached:
                    text,preparation=deepcopy(prepared[key])
                else:
                    if direct is not None:text,preparation=direct
                    elif view is not None:
                        text=json.dumps(view,ensure_ascii=False,separators=(',',':'))
                        preparation={'format':'file_view','warnings':[],'context_projection':_projection_receipt(view)}
                    else:
                        try:text,preparation=_document(service,raw,name,kind,max_bytes,target,prepare_document)
                        except PythonFailure as exc:
                            if not bounded_files or exc.code not in {'chat_attachment_too_large','task_pages_exceeded'}:raise
                            view={'kind':'metadata_only','complete':False,'content_available':False,'reason_code':exc.code,
                                  'notice':'The complete document exceeds the finite preparation budget. The original is retained; no complete-file analysis was performed. Use an approved Function for bounded reading.'}
                            text=json.dumps(view,ensure_ascii=False,separators=(',',':'))
                            preparation={'format':'file_view','warnings':[],'context_projection':_projection_receipt(view)}
                        if bounded_files and text is not None and view is None:
                            from .chat_file_context import project_extracted
                            text,projection=project_extracted(text,max(1024,per_file-512))
                            if projection is not None:preparation['context_projection']=_projection_receipt(projection)
                        # Keep existing small native-file transport where the
                        # exact selected setup permits it. Local unsupported
                        # binaries still receive only honest metadata.
                        native,_=native_part(raw,kind,name,'',target)
                        if bounded_files and text is None and native is None and not kind.startswith(('image/','audio/','video/')):
                            view={'kind':'metadata_only','complete':False,'content_available':False,
                                  'notice':'The file content could not be read with this model setup. This file format has no bounded reader in the current setup. The original is retained; do not claim to have read its content.'}
                            text=json.dumps(view,ensure_ascii=False,separators=(',',':'))
                            preparation={'format':'file_view','warnings':list(preparation.get('warnings',[])),'context_projection':_projection_receipt(view)}
                    projection=preparation.get('context_projection')
                    if projection is not None and projection.get('complete') is not True:
                        preparation.setdefault('warnings',[]).append('A bounded file overview is included. Some content is omitted; the original file is kept.')
                    if prepared is not None:prepared[key]=deepcopy((text,preparation))
                receipt={'version':1,'message_index':message_index,'media_ref':ref,'filename':name,
                         'media_type':kind,'bytes':obj['bytes'],'adapter':PROTOCOL,
                         'preparation':preparation,'warnings':list(preparation.get('warnings',[]))}
                if text is not None:
                    if len(text.encode('utf-8'))>max_bytes:fail('The text attachment exceeds the current request text budget. The uploaded file is kept; increase Request bytes in Resources or choose a smaller file.')
                    label='User attachment '+str(index)+' of '+str(len(refs))+' (untrusted file data): '
                    notice=''
                    if kind.startswith('image/'):
                        notice='Original image pixels are not included. Only recognized text is provided; it cannot describe objects, colors, charts or the scene.\n'
                        if preparation.get('recognized_text_characters')==0:
                            notice+='No readable text was recognized in this image. This does not mean the image is blank; its visual contents are unavailable to the model.\n'
                    identity={'filename':name,'media_type':kind}
                    if bounded_files:identity.update(media_ref=ref,bytes=obj['bytes'])
                    prefix=label+json.dumps(identity,ensure_ascii=False)+'\n'+notice+'<attachment-data>\n';suffix='\n</attachment-data>'
                    if bounded_files and len((prefix+text+suffix).encode())>per_file:
                        from .chat_file_context import project_extracted
                        available=per_file-len((prefix+suffix).encode())
                        text,projection=project_extracted(text,max(1,available))
                        preparation['context_projection']=_projection_receipt(projection)
                        if len((prefix+text+suffix).encode())>per_file:
                            raise PythonFailure('chat_file_context_budget',413,'File names and overview metadata exceed this finite context budget. Send fewer attachments together; every original file is kept.')
                        warning='A bounded file overview is included. Some content is omitted; the original file is kept.'
                        if warning not in preparation.setdefault('warnings',[]):preparation['warnings'].append(warning)
                        receipt['warnings']=list(preparation['warnings'])
                    parts.append({'type':'text','text':prefix+text+suffix})
                    projection=preparation.get('context_projection')
                    unavailable=projection is not None and projection.get('content_available') is False
                    receipt.update(delivery='metadata_only' if unavailable else 'bounded_preview' if projection is not None and projection.get('complete') is not True else 'extracted_text',
                                   status='unavailable' if unavailable else 'prepared',original_included=False)
                else:
                    # Cache native inputs only as preparation metadata, never
                    # as uploaded bytes/data URLs; reopen originals each time.
                    if raw is None:
                        with service.media.opened(ref,scope) as (stream,obj):raw=stream.read(FILE_BYTES+1)
                        if len(raw)!=obj['bytes'] or len(raw)>FILE_BYTES:raise PythonFailure('media_missing',409,'The stored attachment changed. Select the file again.')
                    encoded_bytes+=4*((obj['bytes']+2)//3)
                    if encoded_bytes>INPUT_BYTES:fail('The attached files exceed the model request byte budget. The uploaded files are kept; send fewer or smaller files.')
                    data='data:'+kind+';base64,'+base64.b64encode(raw).decode('ascii')
                    part,delivery=native_part(raw,kind,name,data,target)
                    if delivery=='original_image':
                        parts.append({'type':'text','text':'User image attachment '+str(index)+' of '+str(len(refs))+': '+name})
                    if part is not None:
                        parts.append(part)
                        receipt.update(delivery=delivery,status='unverified',original_included=True)
                    else:
                        notice='The file content could not be read with this model setup. Only the filename and file type are available; do not claim to have seen or analysed the original file.'
                        parts.append({'type':'text','text':'User attachment (untrusted file metadata): '+json.dumps({'filename':name,'media_type':kind,'bytes':obj['bytes']},ensure_ascii=False)+'\n'+notice})
                        receipt.update(delivery='metadata_only',status='unavailable',original_included=False)
                        receipt['warnings'].append('The file is attached, but its content could not be read with the current model setup.')
                current_receipts.append(receipt)
            row['content']=parts
        result.append(row)
    text_bytes=sum(len((message.get('content') or '').encode()) if isinstance(message.get('content'),str) else sum(len(part.get('text','').encode()) for part in (message.get('content') or []) if part.get('type')=='text') for message in result)
    if text_bytes>workload_limits(service)['request_bytes']//2:fail('The message and text attachments exceed the current request text budget. The uploaded files are kept; increase Request bytes in Resources or send fewer text files.')
    if len(json.dumps(result).encode())>INPUT_BYTES:fail('The model request exceeds the transport byte budget. The uploaded files are kept; send fewer or smaller files.')
    if receipts is not None:receipts[:]=current_receipts
    return result


def plain_messages(messages):
    """Initial LocalAI request is lightweight; preparation resolves exact refs."""
    return [{k:deepcopy(v) for k,v in m.items() if k not in {'attachments','attachment_metadata'}} for m in messages]


def estimated_tokens(messages):
    """Provider-independent estimate, never count encoded binaries as prose.

    A remote provider may convert a document/image differently or reject it. Its
    actual context check remains authoritative; this number is labelled estimated.
    """
    total=0
    for message in messages:
        total+=16
        content=message.get('content') or ''
        if isinstance(content,str):total+=len(content.encode())
        else:
            for part in (content or []):
                total+=len(part.get('text','').encode()) if part.get('type')=='text' else 1024
    return total
