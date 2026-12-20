"""Lazy Function table adapter; full selected streams, no preview row ceiling."""
import codecs
import csv
from datetime import date,datetime,time,timedelta
from decimal import Decimal,InvalidOperation
import io
import math
import re


class ArtifactTableError(ValueError):
    def __init__(self,code,message,row_number=None):
        self.code=code;self.row_number=row_number
        super().__init__(message+(f' (row {row_number})' if row_number is not None else ''))


def fail(code,message,row=None):raise ArtifactTableError(code,message,row)


def options_for(value):
    allowed={'sheet','header_row','columns','separator','encoding','date_format','decimal','time_column'}
    if not isinstance(value,dict) or set(value)-allowed:fail('artifact_table_options','Choose supported table reading options.')
    if 'sheet' in value and not isinstance(value['sheet'],str):fail('artifact_table_options','Choose a worksheet name.')
    if 'header_row' in value and (type(value['header_row']) is not int or value['header_row']<0):fail('artifact_table_options','Choose a nonnegative zero-based header row.')
    if 'columns' in value and (not isinstance(value['columns'],list) or any(type(c) not in {int,str} or type(c) is int and c<0 for c in value['columns'])):fail('artifact_table_options','Choose column names or nonnegative indexes.')
    for key,choices in [('separator',{',',';','\t','|'}),('decimal',{'.',','}),('date_format',{'iso','dmy','mdy','excel1900','excel1904'})]:
        if key in value and (not isinstance(value[key],str) or value[key] not in choices):fail('artifact_table_options','Choose a supported '+key.replace('_',' ')+'.')
    if 'time_column' in value and type(value['time_column']) not in {int,str}:fail('artifact_table_options','Choose the time column name or index.')
    encoding=value.get('encoding','utf-8-sig')
    if not isinstance(encoding,str):fail('artifact_table_options','Choose a text encoding.')
    try:codec=codecs.lookup(encoding)
    except LookupError:fail('artifact_table_encoding','This text encoding is unavailable.')
    if not getattr(codec,'_is_text_encoding',False):fail('artifact_table_encoding','Choose a text encoding rather than a binary transform.')
    return dict(value)


def normalize(value,options,row,column,is_time=False):
    if value is None or value=='':return None
    if isinstance(value,(date,datetime,time)):return value.isoformat()
    if type(value) in {int,float,bool}:
        if type(value) is float and not math.isfinite(value):fail('artifact_table_number','Nonfinite numbers cannot be interpreted as table values.',row)
        if is_time and type(value) in {int,float} and options.get('date_format') in {'excel1900','excel1904'}:
            try:return ((datetime(1899,12,30) if options['date_format']=='excel1900' else datetime(1904,1,1))+timedelta(days=value)).isoformat()
            except (ValueError,OverflowError):fail('artifact_table_date','The selected Excel date is outside the datetime range.',row)
        return value
    text=str(value);stripped=text.strip()
    match=re.fullmatch(r'(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})(?:[ T](.+))?',stripped)
    if match:
        if options.get('date_format') not in {'dmy','mdy'}:fail('artifact_table_date_ambiguous','Choose day/month/year or month/day/year before interpreting dates.',row)
        day,month,year=map(int,match.groups()[:3]);clock=match[4]
        if options['date_format']=='mdy':month,day=day,month
        try:return datetime.fromisoformat(f'{year:04}-{month:02}-{day:02}T'+clock.replace('Z','+00:00')).isoformat() if clock else date(year,month,day).isoformat()
        except ValueError:fail('artifact_table_date','A date does not match the selected convention.',row)
    if options.get('date_format')=='iso' and re.match(r'^\d{4}-\d\d-\d\d',stripped):
        try:return datetime.fromisoformat(stripped.replace('Z','+00:00')).isoformat()
        except ValueError:fail('artifact_table_date','A date is not valid ISO 8601.',row)
    if re.fullmatch(r'[+-]?[0-9]+(?:[.,][0-9]+)?',stripped):
        mark=',' if ',' in stripped else '.' if '.' in stripped else None
        if mark is not None and options.get('decimal')!=mark:fail('artifact_table_number_ambiguous','Choose the matching decimal convention before interpreting fractional numbers; grouping separators are not inferred.',row)
        try:
            value=Decimal(stripped.replace(',','.'))
            if value==value.to_integral():value=int(value)
            else:value=float(value)
        except (InvalidOperation,OverflowError,ValueError):fail('artifact_table_number','A numeric field exceeds the supported conversion range.',row)
        if type(value) is float and not math.isfinite(value):fail('artifact_table_number','A numeric field exceeds the supported finite range.',row)
        if is_time and options.get('date_format') in {'excel1900','excel1904'}:return normalize(value,options,row,column,True)
        return value
    return text


def records(rows,options):
    header_index=options.get('header_row',0);header=None
    for row_number,raw in enumerate(rows,1):
        if row_number-1<header_index:continue
        if header is None:
            header=[str(v) if v is not None else 'Column '+str(i+1) for i,v in enumerate(raw)]
            if not header:fail('artifact_table_empty','The selected header row is empty.',row_number)
            indexes=[]
            for column in options.get('columns',list(range(len(header)))):
                if type(column) is int:index=column
                else:
                    if header.count(column)!=1:fail('artifact_table_columns','A selected column is missing or ambiguous; choose its index.',row_number)
                    index=header.index(column)
                if index>=len(header):fail('artifact_table_columns','A selected column index is outside the header.',row_number)
                if index not in indexes:indexes.append(index)
            names=[header[i] for i in indexes]
            if len(set(names))!=len(names):fail('artifact_table_columns','Selected output column names must be unique. Choose one duplicate by index, or use the raw-file reader for an explicit rename.',row_number)
            time_column=options.get('time_column')
            if time_column is None:time_index=None
            elif type(time_column) is int:time_index=time_column
            elif header.count(time_column)==1:time_index=header.index(time_column)
            else:fail('artifact_table_columns','The time column is missing or ambiguous.',row_number)
            if time_index is not None and time_index not in indexes:fail('artifact_table_columns','Select the time column among the output columns.',row_number)
            continue
        if len(raw)!=len(header):fail('artifact_table_row_width','A data row has a different number of columns than the selected header.',row_number)
        yield {header[index]:normalize(raw[index],options,row_number,header[index],index==time_index) for index in indexes}
    if header is None:fail('artifact_table_empty','There is no row at the selected header position.')


def table_rows(client,ref,options):
    options=options_for(options);metadata=client.metadata(ref);kind=metadata['media_type']
    workbook_input=kind in {'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet','application/vnd.ms-excel.sheet.macroEnabled.12'} or str(metadata.get('filename','')).casefold().endswith(('.xlsx','.xlsm'))
    if kind in {'text/csv','text/plain','application/octet-stream'} and not workbook_input:
        with client.open(ref,'rb') as binary:
            with io.TextIOWrapper(binary,encoding=options.get('encoding','utf-8-sig'),newline='') as stream:
                try:
                    separator=options.get('separator')
                    if separator is None:
                        sample=stream.read(8192);stream.seek(0)
                        try:separator=csv.Sniffer().sniff(sample,delimiters=',;\t|').delimiter
                        except csv.Error:fail('artifact_table_separator','Choose the CSV separator explicitly.')
                    yield from records(csv.reader(stream,delimiter=separator,strict=True),options)
                except UnicodeError:fail('artifact_table_encoding','The source is not valid in the selected text encoding.')
                except csv.Error:fail('artifact_table_csv','A CSV row is malformed or exceeds the runtime CSV field-size limit. No source content is included in this error.')
        return
    if workbook_input:
        try:from openpyxl import load_workbook
        except ModuleNotFoundError as exc:
            if exc.name!='openpyxl':raise
            with client.open(ref,'rb') as stream:
                yield from records(workbook_values(stream,options),options)
            return
        with client.open(ref,'rb') as stream:
            macro_file=kind=='application/vnd.ms-excel.sheet.macroEnabled.12' or str(metadata.get('filename','')).casefold().endswith('.xlsm')
            workbook=load_workbook(stream,read_only=True,data_only=True,keep_links=False,**({'keep_vba':False} if macro_file else {}))
            try:
                sheet=options.get('sheet')
                if sheet is None and len(workbook.sheetnames)==1:sheet=workbook.sheetnames[0]
                if sheet not in workbook.sheetnames:fail('artifact_table_sheet','Choose an available worksheet explicitly.')
                yield from records(workbook[sheet].iter_rows(values_only=True),options)
            finally:workbook.close()
        return
    fail('artifact_table_type','This selected artifact is not a CSV or XLSX/XLSM source. Use the raw-file reader for another explicit adapter.')


def workbook_values(stream,options):
    """Read a values-only workbook in a bare Function venv without installing packages.

    Reject unsupported content instead of silently returning a partial worksheet.
    No extraction or evaluation of formulas or linked resources.
    """
    import struct
    import xml.etree.ElementTree as ET
    import zipfile
    def invalid(message):
        fail('artifact_table_workbook',message)
    def tag(el):return el.tag.rsplit('}',1)[-1]
    def rich(el):return ''.join(x.text or '' for x in el.iter() if tag(x)=='t')
    class Member:
        def __init__(self,f,limit):
            self.f=f
            self.left=limit
            self.tail=b''
        def read(self,n=-1):
            block=self.f.read(min(n,self.left+1) if n>=0 else self.left+1)
            self.left-=len(block)
            data=(self.tail+block).replace(b'\0',b'').upper()
            if self.left<0 or b'<!DOCTYPE' in data or b'<!ENTITY' in data:
                invalid('Unsupported or oversized workbook XML.')
            self.tail=data[-16:]
            return block
    def elements(name,key,limit):
        with archive.open(name) as part:
            stack=[]
            for event,el in ET.iterparse(Member(part,limit),events=('start','end')):
                if event=='start':
                    stack.append(el)
                    continue
                stack.pop()
                if tag(el)==key:
                    yield el
                    if stack:stack[-1].remove(el)
                    el.clear()
    def metadata(name):
        with archive.open(name) as part:return ET.parse(Member(part,4<<20)).getroot()
    def numeric(v):
        if re.fullmatch(r'[+-]?\d+',v):return int(v)
        n=float(v)
        if not math.isfinite(n):invalid('Invalid spreadsheet number.')
        return n
    def value(cell):
        kind=cell.get('t','n')
        if kind=='inlineStr':return rich(cell)
        v=next((c.text for c in cell if tag(c)=='v'),None)
        if kind=='e' or (v is None and any(tag(c)=='f' for c in cell)):
            invalid('Save the workbook with calculated, error-free values.')
        if v is None:return None
        if kind=='s':
            if not v.isdigit() or int(v)>=len(strings):invalid('Invalid shared string reference.')
            return strings[int(v)]
        if kind=='b' and v in ('0','1'):return v=='1'
        if kind in ('str','d'):return v
        if kind!='n':invalid('Unsupported cell type.')
        number=numeric(v)
        style=int(cell.get('s','0'))
        if style in dates:
            if not -1e6<number<3e6:invalid('Unsupported spreadsheet date.')
            # Excel's 1900 calendar includes a fictitious Feb 29.
            base=datetime(1904,1,1) if epoch1904 else datetime(1899,12,30)
            if not epoch1904 and 0<number<60:number+=1
            result=base+timedelta(days=number)
            return result.time() if 0<=number<1 else result
        return number
    def read():
        nonlocal epoch1904
        names=archive.namelist()
        if len(names)>8192 or len(names)!=len(set(names)):invalid('Check the workbook directory.')
        workbook=metadata('xl/workbook.xml')
        epoch1904=any(tag(x)=='workbookPr' and x.get('date1904') in ('1','true') for x in workbook)
        relationships=metadata('xl/_rels/workbook.xml.rels')
        sheets={}
        for sheet in workbook.iter():
            if tag(sheet)!='sheet':continue
            name=sheet.get('name')
            ids=[v for k,v in sheet.attrib.items() if k.endswith('}id')]
            if not name or name in sheets or len(ids)!=1 or not ids[0]:
                invalid('Missing or ambiguous worksheet identity.')
            sheets[name]=ids[0]
        selected=options.get('sheet') or (next(iter(sheets)) if len(sheets)==1 else None)
        if selected not in sheets:fail('artifact_table_sheet','Choose an available worksheet explicitly.')
        links=[r for r in relationships if tag(r)=='Relationship' and r.get('Id')==sheets[selected]]
        if len(links)!=1 or links[0].get('TargetMode','Internal')!='Internal':
            invalid('Missing, external or ambiguous worksheet link.')
        link=links[0]
        target=link.get('Target','')
        if not target or '..' in target or '\\' in target:invalid('Invalid worksheet target.')
        filename=target[1:] if target.startswith('/') else 'xl/'+target
        if not filename.startswith('xl/') or filename not in names:invalid('Invalid worksheet target.')
        # A local part alone is insufficient evidence that it contains a worksheet.
        if not link.get('Type'):
            fail('artifact_table_dependency_needed',
                 "The built-in XLSX reader requires a typed worksheet link. Re-save as standard XLSX or CSV, "
                 "or try openpyxl in the Function's declared environment.")
        if not link.get('Type').endswith('/worksheet'):invalid('Not a worksheet.')
        if 'xl/styles.xml' in names:
            formats=set(range(14,23))|{45,46,47}
            styles=metadata('xl/styles.xml')
            for el in styles.iter():
                if tag(el)=='numFmt':
                    fmt=re.sub(r'"[^"]*"|\\.|\[[^]]*\]','',el.get('formatCode',''))
                    if re.search('[ymdhs]',fmt,re.I):formats.add(int(el.get('numFmtId','0')))
            for node in styles:
                if tag(node)=='cellXfs':
                    dates.update(i for i,x in enumerate(node) if int(x.get('numFmtId','0')) in formats)
        if 'xl/sharedStrings.xml' in names:
            for el in elements('xl/sharedStrings.xml','si',96<<20):
                if len(strings)>=1000000:invalid('Too many shared strings.')
                strings.append(rich(el))
        previous=0
        width=None
        for row in elements(filename,'row',512<<20):
            index=int(row.get('r',previous+1))
            if not previous<index<=1048576:invalid('Invalid worksheet row order.')
            if index>previous+1:
                for _ in range(previous+1,index):yield [None]*(width or 0)
            previous=index
            values=[]
            for cell in row:
                if tag(cell)!='c':continue
                pos=len(values)+1
                if cell.get('r'):
                    match=re.fullmatch('([A-Z]{1,3})([0-9]+)',cell.get('r'))
                    if not match or int(match[2])!=index:invalid('Invalid worksheet cell address.')
                    pos=0
                    for ch in match[1]:pos=26*pos+ord(ch)-64
                if not len(values)<pos<=16384:invalid('Invalid worksheet column order.')
                values.extend([None]*(pos-1-len(values)))
                values.append(value(cell))
            if index==options.get('header_row',0)+1:width=len(values)
            if width and len(values)<width:values.extend([None]*(width-len(values)))
            yield values
    dates=set()
    strings=[]
    epoch1904=False
    try:
        stream.seek(0,2)
        stream.seek(max(0,stream.tell()-65557))
        tail=stream.read(65557)
        pos=tail.rfind(b'PK\x05\x06')
        if pos<0 or len(tail)-pos<22 or struct.unpack_from('<I',tail,pos+12)[0]>(8<<20):
            invalid('Invalid workbook directory.')
        with zipfile.ZipFile(stream) as archive:
            yield from read()
    except ArtifactTableError:raise
    except (zipfile.BadZipFile,ET.ParseError,KeyError,ValueError,OverflowError,RuntimeError,NotImplementedError) as exc:
        raise ArtifactTableError('artifact_table_workbook','Unreadable or unsupported workbook. Export a values-only XLSX or CSV.') from exc
