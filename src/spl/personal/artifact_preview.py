"""Bounded data previews. No document code, formulas or optional libraries run."""
import codecs
import csv
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import io
import json
import math
from pathlib import PurePosixPath
import re
import struct
import xml.etree.ElementTree as ET
import zipfile


PREVIEW_BYTES=128<<10
PREVIEW_ROWS=50
PREVIEW_COLUMNS=100
CELL_CHARS=2048
XML_BYTES=2<<20
SHARED_STRINGS_BYTES=16<<20


class ArtifactPreviewError(ValueError):
    def __init__(self,code,message):
        self.code=code;self.public_message=message
        super().__init__(message)


def fail(code,message):raise ArtifactPreviewError(code,message)


def checked_options(value):
    if value is None:return {}
    keys={'sheet','header_row','columns','separator','encoding','date_format','decimal','time_column'}
    if not isinstance(value,dict) or set(value)-keys:fail('source_options_invalid','Choose supported preview options.')
    if 'sheet' in value and not isinstance(value['sheet'],str):fail('source_options_invalid','Choose a worksheet by name.')
    if 'header_row' in value and (type(value['header_row']) is not int or value['header_row']<0):fail('source_options_invalid','Header row is a nonnegative zero-based row number.')
    if 'columns' in value and (not isinstance(value['columns'],list) or any(type(x) not in {str,int} or type(x) is int and x<0 for x in value['columns'])):fail('source_options_invalid','Choose column names or zero-based indexes.')
    if 'separator' in value and (not isinstance(value['separator'],str) or value['separator'] not in {',',';','\t','|'}):fail('source_options_invalid','Choose comma, semicolon, tab or pipe as separator.')
    if 'decimal' in value and (not isinstance(value['decimal'],str) or value['decimal'] not in {'.',','}):fail('source_options_invalid','Choose a decimal point or comma.')
    if 'date_format' in value and (not isinstance(value['date_format'],str) or value['date_format'] not in {'iso','dmy','mdy','excel1900','excel1904'}):fail('source_options_invalid','Choose ISO, day/month/year, month/day/year or an explicit Excel date system.')
    if 'time_column' in value and type(value['time_column']) not in {str,int}:fail('source_options_invalid','Choose a time column name or index.')
    if 'encoding' in value:
        if not isinstance(value['encoding'],str):fail('source_options_invalid','Choose a text encoding.')
        try:codec=codecs.lookup(value['encoding'])
        except LookupError:fail('source_encoding_invalid','This text encoding is unavailable.')
        if not getattr(codec,'_is_text_encoding',False):fail('source_encoding_invalid','Choose a text encoding, rather than a binary transform.')
    return dict(value)


def _issue(code,message,**fields):return dict(code=code,message=message,**fields)


def _cell(value,options,issues,column):
    if value is None or value=='':return None
    if type(value) in {int,float,bool}:return value
    text=str(value)
    if len(text)>CELL_CHARS:
        issues.append(_issue('cell_truncated','A preview cell was shortened; the source is unchanged.',column=column));text=text[:CELL_CHARS]
    stripped=text.strip()
    if re.fullmatch(r'[+-]?[0-9]+(?:[.,][0-9]+)?',stripped):
        if ',' in stripped and 'decimal' not in options:
            issues.append(_issue('number_ambiguous','Choose the decimal convention before converting comma numbers.',column=column));return text
        normalized=stripped.replace(',','.') if options.get('decimal')==',' else stripped
        try:
            number=Decimal(normalized)
            if number.is_finite():
                if number==number.to_integral():return int(number)
                converted=float(number)
                if math.isfinite(converted):return converted
        except (InvalidOperation,OverflowError):pass
    match=re.fullmatch(r'(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})(?:[ T](.+))?',stripped)
    date_format=options.get('date_format')
    if match and date_format not in {'dmy','mdy'}:
        issues.append(_issue('date_ambiguous','Choose day/month/year or month/day/year before converting dates.',column=column));return text
    if match and date_format in {'dmy','mdy'}:
        day,month,year=map(int,match.groups()[:3]);clock=match[4]
        if date_format=='mdy':month,day=day,month
        try:return datetime.fromisoformat(f'{year:04}-{month:02}-{day:02}T'+clock.replace('Z','+00:00')).isoformat() if clock else datetime(year,month,day).date().isoformat()
        except ValueError:issues.append(_issue('date_invalid','A date does not match the selected convention.',column=column));return text
    if date_format=='iso' and re.match(r'^\d{4}-\d\d-\d\d',stripped):
        try:return datetime.fromisoformat(stripped.replace('Z','+00:00')).isoformat()
        except ValueError:issues.append(_issue('date_invalid','A date is not valid ISO 8601.',column=column))
    return text


def _table(rows,options,issues,*,truncated=False,extra=None):
    header=options.get('header_row',0)
    if header>=len(rows):
        return dict(kind='table',columns=[],rows=[],sampled_rows=0,truncated=truncated,issues=issues+[_issue('table_empty','There are no rows at the selected header position.')],**(extra or {}))
    names=[str(v) if v is not None else 'Column '+str(i+1) for i,v in enumerate(rows[header][:PREVIEW_COLUMNS])]
    if len(set(names))!=len(names):issues.append(_issue('duplicate_columns','Some column names repeat. Select those columns by index.'))
    selected=options.get('columns',list(range(len(names))))
    indexes=[]
    for column in selected:
        if type(column) is int:index=column
        else:
            if names.count(column)!=1:fail('source_column_invalid','A selected column is missing or ambiguous; select its index.')
            index=names.index(column)
        if index>=len(names):fail('source_column_invalid','A selected column is outside the previewed header.')
        if index not in indexes:indexes.append(index)
    data=[]
    for row in rows[header+1:header+1+PREVIEW_ROWS]:
        if len(row)!=len(names):issues.append(_issue('row_width','A sampled row has a different number of columns.'))
        data.append([_cell(row[index] if index<len(row) else None,options,issues,names[index]) for index in indexes])
    time_column=options.get('time_column')
    if time_column is not None:
        time_index=time_column if type(time_column) is int else names.index(time_column) if names.count(time_column)==1 else -1
        if time_index not in indexes:fail('source_column_invalid','Select the time column in the preview.')
        position=indexes.index(time_index);seen=set()
        for row in data:
            value=row[position]
            if options.get('date_format') in {'excel1900','excel1904'} and type(value) in {int,float}:
                try:value=((datetime(1899,12,30) if options['date_format']=='excel1900' else datetime(1904,1,1))+timedelta(days=value)).isoformat();row[position]=value
                except (OverflowError,ValueError):issues.append(_issue('date_invalid','An Excel date is outside the supported datetime range.',column=names[time_index]))
            if value is not None and value in seen:issues.append(_issue('duplicate_time','Duplicate timestamps occur in the sampled rows.',column=names[time_index]));break
            seen.add(value)
    unique=[];seen=set()
    for issue in issues:
        key=json.dumps(issue,sort_keys=True)
        if key not in seen:unique.append(issue);seen.add(key)
    columns=[]
    for position,index in enumerate(indexes):
        values=[row[position] for row in data if row[position] is not None]
        kinds=sorted({('boolean' if type(v) is bool else 'number' if type(v) in {int,float} else 'text') for v in values})
        columns.append(dict(index=index,name=names[index],sample_types=kinds or ['empty'],sample_nulls=sum(row[position] is None for row in data)))
    if not data:unique.append(_issue('table_empty','The selected worksheet has a header but no data rows.'))
    return dict(kind='table',columns=columns,rows=data,sampled_rows=len(data),truncated=truncated or len(rows)>header+1+PREVIEW_ROWS,issues=unique,**(extra or {}))


def csv_preview(stream,options,size):
    raw=stream.read(PREVIEW_BYTES+1);truncated=len(raw)>PREVIEW_BYTES or size>PREVIEW_BYTES
    try:text=codecs.getincrementaldecoder(options.get('encoding','utf-8-sig'))().decode(raw[:PREVIEW_BYTES],final=not truncated)
    except UnicodeError:fail('source_encoding_required','The sample is not valid in this encoding. Choose the correct encoding.')
    if truncated:
        # Never present a cut final record as a complete row.
        last=text.rfind('\n');text=text[:last+1] if last>=0 else ''
    separator=options.get('separator');issues=[]
    if separator is None:
        try:separator=csv.Sniffer().sniff(text[:8192],delimiters=',;\t|').delimiter
        except csv.Error:
            return dict(kind='table',columns=[],rows=[],sampled_rows=0,truncated=truncated,issues=[_issue('separator_required','Choose the separator; it could not be determined from this sample.')],separator=None)
    rows=[];reader=csv.reader(io.StringIO(text),delimiter=separator,strict=True)
    maximum=options.get('header_row',0)+PREVIEW_ROWS+2
    # A distant header is a bounded preview request, not an unlimited scan.
    if maximum>10000:fail('source_preview_range','Choose a header within the first 10,000 rows for preview. Full data remains available to an approved Function.')
    try:
        for row in reader:
            rows.append(row[:PREVIEW_COLUMNS])
            if len(row)>PREVIEW_COLUMNS:issues.append(_issue('columns_truncated','Only the first 100 columns are previewed.'))
            if len(rows)>=maximum:truncated=True;break
    except csv.Error:fail('source_csv_invalid','The sampled rows are not valid CSV for the selected separator.')
    return _table(rows,options,issues,truncated=truncated,extra=dict(separator=separator,encoding=options.get('encoding','utf-8-sig'),total_rows=None))


class _Limited:
    def __init__(self,stream,maximum=XML_BYTES):self.stream=stream;self.remaining=maximum;self.tail=b''
    def read(self,size=-1):
        if self.remaining<=0:raise EOFError('preview budget')
        raw=self.stream.read(min(self.remaining,max(0,size) if size>=0 else self.remaining));self.remaining-=len(raw)
        checked=(self.tail+raw).replace(b'\0',b'').upper()
        if b'<!DOCTYPE' in checked or b'<!ENTITY' in checked:fail('source_xlsx_invalid','XML entity declarations are unavailable for preview.')
        self.tail=raw[-16:]
        return raw


def _xml_member(archive,name,maximum=256<<10):
    try:
        with archive.open(name) as member:raw=member.read(maximum+1)
    except KeyError:fail('source_xlsx_invalid','The workbook is missing required metadata.')
    if len(raw)>maximum:fail('source_preview_limit','Workbook metadata exceeds the bounded preview budget. Read it with an approved Function.')
    checked=raw.replace(b'\0',b'').upper()
    if b'<!DOCTYPE' in checked or b'<!ENTITY' in checked:fail('source_xlsx_invalid','XML entity declarations are unavailable for preview.')
    try:return ET.fromstring(raw)
    except ET.ParseError:fail('source_xlsx_invalid','The workbook metadata is invalid.')


def xlsx_preview(stream,options,*,header_only=False):
    issues=[];rows=[];strings={};needed=set();truncated=False;formula_cells=0;formula_missing=0;formula_errors=0;dimension=None
    try:
        # ZipFile normally materializes the complete central directory. Bound
        # that metadata before constructing it, independently of file size.
        stream.seek(0,2);length=stream.tell();stream.seek(max(0,length-65557));tail=stream.read(65557)
        end=tail.rfind(b'PK\x05\x06')
        if end<0 or len(tail)-end<22:fail('source_xlsx_invalid','This file has no valid XLSX archive directory.')
        directory_bytes=struct.unpack_from('<I',tail,end+12)[0]
        if directory_bytes>XML_BYTES:fail('source_preview_limit','The workbook archive directory exceeds the bounded preview budget. Read the full workbook with an approved Function.')
        stream.seek(0)
        archive=zipfile.ZipFile(stream)
        with archive:
            workbook=_xml_member(archive,'xl/workbook.xml');relationships=_xml_member(archive,'xl/_rels/workbook.xml.rels')
            rels={r.attrib.get('Id'):r.attrib.get('Target','') for r in relationships if r.attrib.get('TargetMode')!='External'}
            sheets=[dict(name=s.attrib.get('name',''),state=s.attrib.get('state','visible'),relationship=s.attrib.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')) for s in workbook.iter() if s.tag.rsplit('}',1)[-1]=='sheet']
            names=[s['name'] for s in sheets]
            summary=dict(sheet_count=len(sheets),sheets=[{key:sheet[key] for key in ('name','state')} for sheet in sheets],macros_present=any(name.casefold().endswith('/vbaproject.bin') for name in archive.namelist()),macros_executed=False,formulas_evaluated=False)
            selected=options.get('sheet')
            if selected is None and len(names)==1:selected=names[0]
            if selected not in names:
                return dict(kind='table',sheets=names,workbook=summary,selected_sheet=None,columns=[],rows=[],sampled_rows=0,truncated=False,issues=[_issue('sheet_required','Choose a worksheet to preview.')])
            target=rels.get(next(s['relationship'] for s in sheets if s['name']==selected),'')
            path=PurePosixPath(target.lstrip('/')) if target.startswith('/') else PurePosixPath('xl')/target
            if '..' in path.parts or not str(path).startswith('xl/'):fail('source_xlsx_invalid','The worksheet path is outside the workbook.')
            maximum=options.get('header_row',0)+PREVIEW_ROWS+2
            if maximum>10000:fail('source_preview_range','Choose a header within the first 10,000 rows for preview.')
            row_number=0
            with archive.open(str(path)) as member:
                try:
                    for _,element in ET.iterparse(_Limited(member),events=('end',)):
                        if element.tag.rsplit('}',1)[-1]=='dimension':dimension=element.get('ref')
                        if element.tag.rsplit('}',1)[-1]!='row':continue
                        if header_only:
                            number=element.get('r',str(row_number+1))
                            if not number.isascii() or not number.isdigit() or len(number)>8:
                                fail('source_header_unknown','Invalid worksheet row number.')
                            row_number=int(number)
                            if row_number!=options.get('header_row',0)+1:
                                element.clear()
                                continue
                        row=[]
                        for cell in element:
                            address=cell.attrib.get('r','A1');letters=re.match('[A-Z]+',address);index=0
                            for char in letters[0] if letters else 'A':index=index*26+ord(char)-64
                            index-=1
                            if header_only and not 0<=index<16384:
                                fail('source_header_unknown','Worksheet header exceeds the supported width.')
                            if not header_only and index>=PREVIEW_COLUMNS:truncated=True;continue
                            while len(row)<=index:row.append(None)
                            tag=lambda node:node.tag.rsplit('}',1)[-1]
                            value=next((c.text for c in cell if tag(c)=='v'),None)
                            if any(tag(c)=='f' for c in cell):
                                formula_cells+=1;formula_missing+=value in {None,''};formula_errors+=cell.attrib.get('t')=='e'
                                issues.append(_issue('formulas_not_executed','Formula cells show saved cached values only; no formula was executed.'))
                            if cell.attrib.get('t')=='s' and value is not None:
                                try:key=int(value)
                                except ValueError:fail('source_xlsx_invalid','The workbook contains an invalid shared string reference.')
                                needed.add(key);row[index]=('shared',key)
                            elif cell.attrib.get('t')=='inlineStr':row[index]=''.join(c.text or '' for c in cell.iter() if tag(c)=='t')[:None if header_only else CELL_CHARS]
                            else:row[index]=value
                        rows.append(row);element.clear()
                        if header_only:break
                        if len(rows)>=maximum:truncated=True;break
                except EOFError:truncated=True;issues.append(_issue('preview_truncated','The worksheet exceeded the bounded preview budget.'))
            if needed:
                try:member=archive.open('xl/sharedStrings.xml')
                except KeyError:fail('source_xlsx_invalid','The workbook shared strings are missing.')
                with member:
                    index=0
                    try:
                        parser=ET.iterparse(_Limited(member,SHARED_STRINGS_BYTES),events=('start','end'));_,root=next(parser)
                        for event,element in parser:
                            if event!='end':continue
                            if element.tag.rsplit('}',1)[-1]!='si':continue
                            if index in needed:strings[index]=''.join(e.text or '' for e in element.iter() if e.tag.rsplit('}',1)[-1]=='t')[:None if header_only else CELL_CHARS]
                            index+=1;element.clear();root.clear()
                            if needed<=strings.keys():break
                    except EOFError:truncated=True;issues.append(_issue('strings_truncated','Some shared strings exceed the preview budget. Full data remains unchanged.'))
            if header_only and (not rows or truncated or formula_cells or not needed<=strings.keys()):
                fail('source_header_unknown','The selected header could not be read completely. Check the row, sheet and formula cells.')
            for row in rows:
                for index,value in enumerate(row):
                    if isinstance(value,tuple):row[index]=strings.get(value[1],'[Shared string outside preview]')
            if header_only:return {'header':rows[0],'selected_sheet':selected}
            if formula_missing:issues.append(_issue('formula_cache_missing','Some sampled formula cells have no saved result. Recalculate the workbook in its spreadsheet application before relying on those values.'))
            if formula_errors:issues.append(_issue('formula_cache_error','Some sampled formula cells contain saved spreadsheet errors. They are not valid numeric observations.'))
            return _table(rows,options,issues,truncated=truncated,extra=dict(sheets=names,workbook=summary,selected_sheet=selected,total_rows=None,declared_dimension=dimension,dimension_is_record_count=False,formula_sample=dict(cells=formula_cells,missing_cached_values=formula_missing,cached_errors=formula_errors)))
    except (zipfile.BadZipFile,KeyError,ET.ParseError,RuntimeError,NotImplementedError):fail('source_xlsx_invalid','This file is not a supported unencrypted XLSX workbook.')


def _file_preview(stream,metadata,options):
    name=metadata.get('display_filename') or metadata.get('filename','');suffix=PurePosixPath(name).suffix.casefold();kind=metadata['media_type']
    if suffix=='.csv' or kind=='text/csv':return csv_preview(stream,options,metadata['bytes'])
    if suffix in {'.xlsx','.xlsm'} or kind in {'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet','application/vnd.ms-excel.sheet.macroEnabled.12'}:return xlsx_preview(stream,options)
    if suffix in {'.txt','.md','.json'} or kind in {'text/plain','text/markdown','application/json'}:
        raw=stream.read(PREVIEW_BYTES+1);truncated=len(raw)>PREVIEW_BYTES
        try:text=raw[:PREVIEW_BYTES].decode(options.get('encoding','utf-8-sig'),errors='strict')
        except UnicodeError:
            if truncated:
                try:text=raw[:PREVIEW_BYTES].decode(options.get('encoding','utf-8-sig'),errors='ignore')
                except UnicodeError:fail('source_encoding_required','Choose the correct text encoding.')
            else:fail('source_encoding_required','Choose the correct text encoding.')
        if suffix=='.json' or kind=='application/json':
            if truncated or len(raw)>32768:return dict(kind='json',text=text[:32768],truncated=True,issues=[_issue('json_preview_truncated','This is a partial JSON text sample, not a parsed complete value.')])
            try:value=json.loads(text,parse_constant=lambda _:fail('source_json_invalid','Nonfinite JSON values are unavailable.'))
            except (ValueError,RecursionError):fail('source_json_invalid','The selected file is not valid JSON.')
            return dict(kind='json',value=value,truncated=False,issues=[])
        return dict(kind='markdown' if suffix=='.md' else 'text',text=text[:32768],truncated=truncated or len(text)>32768,issues=[])
    return dict(kind='image' if kind.startswith('image/') else 'audio' if kind.startswith('audio/') else 'opaque',truncated=False,download=True,issues=[])


def file_preview(stream,metadata,options):
    result=_file_preview(stream,metadata,options)
    return {**result,'is_preview':True,'read_scope':'bounded_sample','full_data_available':True,
            'full_read':'Use client.artifacts.rows(ref, options) or client.artifacts.open(ref) in an approved Function. A preview is not the complete dataset.',
            'limits':dict(text_bytes=PREVIEW_BYTES,rows=PREVIEW_ROWS,columns=PREVIEW_COLUMNS,cell_characters=CELL_CHARS,worksheet_xml_bytes=XML_BYTES,shared_strings_xml_bytes=SHARED_STRINGS_BYTES)}


def compact_preview(preview,maximum_bytes=8192):
    """Structured model-facing overview, never an opaque prefix of table JSON."""
    if type(maximum_bytes) is not int or not 1024<=maximum_bytes<=65536:fail('source_preview_budget','Choose an overview budget from 1 to 64 KiB.')
    result={key:preview[key] for key in ('kind','is_preview','read_scope','full_data_available','full_read','limits','truncated','total_rows','sampled_rows','selected_sheet','declared_dimension','dimension_is_record_count','formula_sample') if key in preview}
    columns=preview.get('columns',[]);rows=preview.get('rows',[]);sheets=preview.get('workbook',{}).get('sheets',[])
    result['columns']=[{**column,'name':str(column.get('name',''))[:160]} for column in columns[:24]]
    result['rows']=[[cell[:160] if isinstance(cell,str) else cell for cell in row[:24]] for row in rows[:5]]
    if preview.get('workbook'):
        result['workbook']={key:value for key,value in preview['workbook'].items() if key!='sheets'}
        result['workbook']['sheets']=[{'name':str(sheet.get('name',''))[:160],'state':sheet.get('state','visible')} for sheet in sheets[:24]]
    result['issues']=[{'code':issue.get('code'),'message':str(issue.get('message',''))[:240]} for issue in preview.get('issues',[])[:8]]
    if 'text' in preview:result['text']=preview['text'][:2048]
    elif 'value' in preview:result['text']=json.dumps(preview['value'],ensure_ascii=False,separators=(',',':'))[:2048]
    if preview.get('items'):result['items']=[{key:item.get(key) for key in ('filename','bytes','media_type','media_ref')} for item in preview['items'][:8]]
    result['projection']={'maximum_bytes':maximum_bytes,'complete_dataset':False}
    def counts():
        result['projection'].update(rows_returned=len(result['rows']),sample_rows_omitted=max(0,len(rows)-len(result['rows'])),columns_omitted=max(0,len(columns)-len(result['columns'])),sheets_omitted=max(0,len(sheets)-len(result.get('workbook',{}).get('sheets',[]))),values_may_be_shortened=True)
    counts()
    while len(json.dumps(result,ensure_ascii=False,separators=(',',':')).encode('utf-8'))>maximum_bytes:
        if result['rows']:result['rows'].pop()
        elif result.get('text'):result['text']=result['text'][:len(result['text'])//2]
        elif result.get('items'):result['items'].pop()
        elif result.get('workbook',{}).get('sheets'):result['workbook']['sheets'].pop()
        elif result['columns']:result['columns'].pop()
        elif result['issues']:result['issues'].pop()
        else:fail('source_preview_budget','The overview metadata exceeds this budget. Use a larger overview budget or the full artifact reader.')
        counts()
    return result
