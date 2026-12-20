"""Complete bounded Office document data for Chat; no programs or formulas run.

This is deliberately separate from row-limited source previews. Known documents
are either represented completely within the chosen work/output budgets or fail;
unknown opaque formats return None and keep the caller's normal file transport.
"""
import io
import json
from pathlib import PurePosixPath
import re
import struct
import xml.etree.ElementTree as ET
import zipfile

from .local_python.service import PythonFailure

MAX_DIRECTORY=2<<20
MAX_ENTRIES=2048
MAX_XML_PART=8<<20
MAX_XML_TOTAL=32<<20
MAX_XML_NODES=500_000
MAX_DEPTH=128
MAX_CELLS=100_000
MAX_OUTPUT=8<<20
MIMES={
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet':'xlsx',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document':'docx',
}
BUILTIN_FORMATS={0:'General',14:'mm-dd-yy',15:'d-mmm-yy',16:'d-mmm',17:'mmm-yy',18:'h:mm AM/PM',19:'h:mm:ss AM/PM',20:'h:mm',21:'h:mm:ss',22:'m/d/yy h:mm',45:'mm:ss',46:'[h]:mm:ss',47:'mmss.0'}


def _invalid(message):raise PythonFailure('chat_document_invalid',422,message+' The uploaded file is kept.')
def _limit():raise PythonFailure('chat_attachment_too_large',413,'Complete document data exceeds the Chat document work or text budget. The uploaded file is kept; increase Request bytes in Resources or send a smaller document.')
def _tag(element):return element.tag.rsplit('}',1)[-1]
def _attr(element,name,default=None):return next((v for k,v in element.attrib.items() if k.rsplit('}',1)[-1]==name),default)


class _Output:
    def __init__(self,maximum):self.maximum=maximum;self.value=bytearray()
    def write(self,value):
        raw=value.encode('utf-8')
        if len(self.value)+len(raw)>self.maximum:_limit()
        self.value.extend(raw)
    def item(self,value):self.write(json.dumps(value,ensure_ascii=False,separators=(',',':')))
    def text(self):return self.value.decode('utf-8')


class _Archive:
    def __init__(self,raw,maximum):
        # Bound the central directory before ZipFile constructs its complete list.
        tail=raw[-65557:];end=tail.rfind(b'PK\x05\x06')
        if end<0 or len(tail)-end<22:_invalid('The document has no valid ZIP directory.')
        _,disk,start_disk,on_disk,entries,size,offset,comment=struct.unpack_from('<4s4H2IH',tail,end)
        if len(tail)-end!=22+comment or disk or start_disk or on_disk!=entries:_invalid('Split or invalid document archives cannot be read.')
        if entries==65535 or size==0xffffffff or offset==0xffffffff:_limit()
        if entries>MAX_ENTRIES or size>min(MAX_DIRECTORY,maximum*4+65536):_limit()
        if offset+size>len(raw)-22-comment:_invalid('The document ZIP directory is outside the file.')
        self.archive=zipfile.ZipFile(io.BytesIO(raw));infos=self.archive.infolist()
        if len(infos)!=entries or len(infos)>MAX_ENTRIES:_invalid('The document ZIP directory is inconsistent.')
        self.names=set();self.infos={};self.used=0;self.nodes=0
        self.part_limit=min(MAX_XML_PART,maximum*4+65536)
        self.total_limit=min(MAX_XML_TOTAL,maximum*16+262144)
        for info in infos:
            name=info.filename;path=PurePosixPath(name)
            if not name or name.startswith('/') or '\\' in name or '..' in path.parts or name in self.names:_invalid('The document contains an ambiguous or unsafe package path.')
            if info.flag_bits&1 or info.compress_type not in {zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED}:_invalid('Encrypted or unsupported compressed document parts cannot be read.')
            self.names.add(name);self.infos[name]=info
    def close(self):self.archive.close()
    def xml(self,name):
        info=self.infos.get(name)
        if info is None:_invalid('The document is missing required XML data.')
        if info.file_size>self.part_limit or self.used+info.file_size>self.total_limit:_limit()
        with self.archive.open(info) as member:raw=member.read(self.part_limit+1)
        self.used+=len(raw)
        if len(raw)>self.part_limit or self.used>self.total_limit:_limit()
        if len(raw)!=info.file_size:_invalid('A document XML part changed while reading.')
        checked=raw.replace(b'\0',b'').upper()
        if b'<!DOCTYPE' in checked or b'<!ENTITY' in checked:_invalid('XML entity declarations cannot be read as Chat document data.')
        parser=ET.iterparse(io.BytesIO(raw),events=('start','end'));depth=0
        for event,_ in parser:
            if event=='start':
                depth+=1;self.nodes+=1
                if self.nodes>MAX_XML_NODES or depth>MAX_DEPTH:_limit()
            else:depth-=1
        return parser.root


def _part(base,target):
    if not target or '\\' in target or '?' in target or '#' in target or ':' in target:_invalid('A document part relationship is not an internal package path.')
    path=PurePosixPath(target.lstrip('/')) if target.startswith('/') else PurePosixPath(base).parent/target
    if '..' in path.parts:_invalid('A document part relationship leaves its package directory.')
    return str(path)


def _relationships(archive,name):
    result={};root=archive.xml(name)
    if _tag(root)!='Relationships':_invalid('The workbook relationships are invalid.')
    for row in root:
        identity=row.get('Id')
        if not identity or identity in result:_invalid('The workbook relationship IDs are missing or repeated.')
        result[identity]=dict(target=row.get('Target',''),external=row.get('TargetMode')=='External',kind=row.get('Type','').rsplit('/',1)[-1])
    return result


def _number(value,description):
    if not isinstance(value,str) or not re.fullmatch(r'\d{1,10}',value):_invalid('The document contains an invalid '+description+'.')
    return int(value)


def _string_data(element):
    text=[];phonetics=[]
    for child in element:
        tag=_tag(child)
        if tag=='t':text.append(child.text or '')
        elif tag=='r':text.extend(node.text or '' for node in child if _tag(node)=='t')
        elif tag=='rPh':phonetics.append(dict(text=''.join(node.text or '' for node in child if _tag(node)=='t'),**child.attrib))
    return ''.join(text),phonetics


def _xlsx(archive,out):
    workbook=archive.xml('xl/workbook.xml');rels=_relationships(archive,'xl/_rels/workbook.xml.rels')
    if _tag(workbook)!='workbook':_invalid('The workbook XML body is invalid.')
    sheets=[row for row in workbook.iter() if _tag(row)=='sheet']
    if not sheets:_invalid('The workbook contains no worksheets.')
    strings=[];styles=[];formats=dict(BUILTIN_FORMATS);used_formats=set();auxiliary=set()
    for rel in rels.values():
        if rel['external'] or rel['kind'] not in {'sharedStrings','styles'}:continue
        if rel['kind'] in auxiliary:_invalid('The workbook has repeated shared-string or style tables.')
        auxiliary.add(rel['kind'])
        root=archive.xml(_part('xl/workbook.xml',rel['target']))
        if rel['kind']=='sharedStrings':
            if _tag(root)!='sst':_invalid('The workbook shared string table is invalid.')
            strings=[_string_data(row) for row in root if _tag(row)=='si']
        else:
            if _tag(root)!='styleSheet':_invalid('The workbook style table is invalid.')
            for row in root.iter():
                if _tag(row)=='numFmt':formats[_number(row.get('numFmtId'),'number format ID')]=row.get('formatCode','')
                elif _tag(row)=='cellXfs':styles=[_number(x.get('numFmtId','0'),'number format ID') for x in row]
    date1904=next((row.get('date1904') in {'1','true'} for row in workbook.iter() if _tag(row)=='workbookPr'),False)
    out.write('{"format":"xlsx","scope":"All stored worksheet cells; formulas are not evaluated. Numeric and date values retain their exact stored text. Formula values are saved caches, which may be absent or stale.","date_system":')
    out.item('1904' if date1904 else '1900');out.write(',"sheets":[');cell_count=0;seen_names=set()
    for sheet_index,sheet in enumerate(sheets):
        name=sheet.get('name','');identity=_attr(sheet,'id');rel=rels.get(identity)
        if not name or name in seen_names or not rel or rel['external'] or rel['kind']!='worksheet':_invalid('The workbook worksheet names or relationships are unavailable or ambiguous.')
        seen_names.add(name);root=archive.xml(_part('xl/workbook.xml',rel['target']))
        if _tag(root)!='worksheet':_invalid('A workbook worksheet XML body is invalid.')
        if sheet_index:out.write(',')
        out.write('{"name":');out.item(name)
        if sheet.get('state','visible')!='visible':out.write(',"state":');out.item(sheet.get('state'))
        out.write(',"cells":[');first=True;previous_row=0;seen_cells=set()
        for row in root.iter():
            if _tag(row)!='row':continue
            row_number=_number(row.get('r',str(previous_row+1)),'worksheet row');previous_row=row_number;column=0
            if not 1<=row_number<=1048576:_invalid('A worksheet row is outside the XLSX range.')
            for cell in row:
                if _tag(cell)!='c':continue
                address=cell.get('r');column+=1
                if address:
                    match=re.fullmatch(r'([A-Z]{1,3})([1-9][0-9]{0,6})',address)
                    if not match or int(match[2])!=row_number:_invalid('A worksheet cell address is invalid.')
                    column=0
                    for letter in match[1]:column=column*26+ord(letter)-64
                else:
                    value=column;letters=''
                    while value:value,digit=divmod(value-1,26);letters=chr(65+digit)+letters
                    address=letters+str(row_number)
                if column>16384 or address in seen_cells:_invalid('A worksheet cell is outside the XLSX range or is repeated.')
                seen_cells.add(address);kind=cell.get('t','n');value=next((node.text for node in cell if _tag(node)=='v'),None);formula=next((node for node in cell if _tag(node)=='f'),None);phonetics=[]
                if kind=='s':
                    index=_number(value,'shared string reference')
                    if index>=len(strings):_invalid('A worksheet shared string reference is missing.')
                    value,phonetics=strings[index]
                elif kind=='inlineStr':
                    inline=next((node for node in cell if _tag(node)=='is'),None)
                    value,phonetics=_string_data(inline) if inline is not None else ('',[])
                record=dict(cell=address,type=kind)
                if phonetics:record['phonetic_annotations']=phonetics
                if formula is not None:
                    record['formula']=formula.text or ''
                    if formula.attrib:record['formula_attributes']=dict(formula.attrib)
                    record['cached_value']=value
                elif value is not None:record['value']=value
                else:continue
                if 's' in cell.attrib:
                    index=_number(cell.get('s'),'cell style reference')
                    if index>=len(styles) and not(index==0 and not styles):_invalid('A worksheet cell style reference is missing.')
                    format_id=styles[index] if styles else 0
                    if format_id:record['number_format']=format_id;used_formats.add(format_id)
                cell_count+=1
                if cell_count>MAX_CELLS:_limit()
                if not first:out.write(',')
                first=False;out.item(record)
        out.write(']}')
    out.write('],"number_formats":');out.item({str(k):formats.get(k,'Built-in format '+str(k)) for k in sorted(used_formats)})
    names=[dict(name=row.get('name',''),value=row.text or '',**({'sheet_index':row.get('localSheetId')} if 'localSheetId' in row.attrib else {})) for row in workbook.iter() if _tag(row)=='definedName']
    if names:out.write(',"defined_names":');out.item(names)
    out.write('}')


def _paragraph(element):
    text=[];instructions=[];deleted=[];symbols=[];embedded=False
    for node in element.iter():
        tag=_tag(node)
        if tag=='t':text.append(node.text or '')
        elif tag=='delText':deleted.append(node.text or '')
        elif tag=='instrText':instructions.append(node.text or '')
        elif tag=='tab':text.append('\t')
        elif tag in {'br','cr'}:text.append('\n')
        elif tag=='noBreakHyphen':text.append('\u2011')
        elif tag=='softHyphen':text.append('\u00ad')
        elif tag in {'footnoteReference','endnoteReference','commentReference'}:text.append('['+tag+':'+str(_attr(node,'id',''))+']')
        elif tag=='sym':symbols.append(dict(character=_attr(node,'char',''),font=_attr(node,'font','')))
        elif tag in {'drawing','object','pict'}:embedded=True
    result={'text':''.join(text)}
    if instructions:result['field_instructions']=instructions
    if deleted:result['deleted_text']=deleted
    if symbols:result['symbols']=symbols
    if embedded:result['embedded_content_not_decoded']=True
    return result


def _wrapped_children(element,wanted,barrier):
    for child in element:
        tag=_tag(child)
        if tag==wanted:yield child
        elif tag!=barrier:yield from _wrapped_children(child,wanted,barrier)


def _blocks(element):
    result=[]
    for child in element:
        tag=_tag(child)
        if tag=='p':result.append(_paragraph(child))
        elif tag=='tbl':result.append({'table':[[_blocks(cell) for cell in _wrapped_children(row,'tc','tr')] for row in _wrapped_children(child,'tr','tbl')]})
        elif tag in {'footnote','endnote','comment'}:result.append({'kind':tag,'id':_attr(child,'id',''),'blocks':_blocks(child)})
        elif tag=='altChunk':_invalid('The document contains imported text parts that cannot be completely represented as WordprocessingML.')
        else:result.extend(_blocks(child))
    return result


def _docx(archive,out):
    if 'word/document.xml' not in archive.names:_invalid('The Word document body is missing.')
    out.write('{"format":"docx","scope":"All stored WordprocessingML text, tables, headers, footers, notes and comments. Fields, formulas and macros are not evaluated; embedded images and objects are not decoded.","parts":[');first=True
    candidates=sorted(name for name in archive.names if name.startswith('word/') and name.endswith('.xml') and '/_rels/' not in name)
    candidates.remove('word/document.xml');candidates.insert(0,'word/document.xml')
    for name in candidates:
        root=archive.xml(name)
        if name=='word/document.xml' and _tag(root)!='document':_invalid('The Word document XML body is invalid.')
        if _tag(root) not in {'document','hdr','ftr','footnotes','endnotes','comments','glossaryDocument'}:continue
        if any(_tag(node)=='altChunk' for node in root.iter()):_invalid('The document contains imported text parts that cannot be completely represented as WordprocessingML.')
        if not first:out.write(',')
        first=False;out.item({'part':name,'blocks':_blocks(root)})
    out.write(']')
    embedded=sorted(name for name in archive.names if name.startswith(('word/media/','word/embeddings/')) and not name.endswith('/'))
    if embedded:out.write(',"embedded_parts_not_decoded":');out.item(embedded)
    out.write('}')


def document_text(raw,filename,media_type,*,max_bytes):
    """Return complete structured text for supported Office data, or None.

    Callers mark this as untrusted user data and retain their whole-request text
    budget. Work is also bounded by max_bytes; no partial string is returned.
    """
    suffix=PurePosixPath(filename or '').suffix.casefold().lstrip('.')
    kind=suffix if suffix in {'xlsx','docx'} else MIMES.get((media_type or '').split(';',1)[0].strip().casefold())
    if kind is None:return None
    if type(max_bytes) is not int or max_bytes<1:_limit()
    maximum=min(max_bytes,MAX_OUTPUT);archive=None
    try:
        archive=_Archive(raw,maximum);out=_Output(maximum)
        (_xlsx if kind=='xlsx' else _docx)(archive,out)
        return out.text()
    except (zipfile.BadZipFile,LookupError,ET.ParseError,RuntimeError,NotImplementedError,UnicodeError,ValueError):
        _invalid('The file is not a supported unencrypted '+kind.upper()+' document.')
    finally:
        if archive is not None:archive.close()
