"""Complete Chat Office-data preparation uses only synthetic, in-memory packages."""
import io
import json
import zipfile

import pytest

from spl.personal.chat_documents import document_text
from spl.personal.local_python.service import PythonFailure

S='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
R='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
P='http://schemas.openxmlformats.org/package/2006/relationships'
W='http://schemas.openxmlformats.org/wordprocessingml/2006/main'


def package(parts):
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,'w',compression=zipfile.ZIP_DEFLATED) as archive:
        for name,value in parts.items():archive.writestr(name,value)
    return stream.getvalue()


def workbook(*,second=None,date1904=False):
    return {
        'xl/workbook.xml':f'<workbook xmlns="{S}" xmlns:r="{R}"><workbookPr date1904="{int(date1904)}"/><sheets><sheet name="Sales" sheetId="1" r:id="one"/><sheet name="Hidden notes" sheetId="2" state="hidden" r:id="two"/></sheets><definedNames><definedName name="Revenue">Sales!$B$2</definedName></definedNames></workbook>',
        'xl/_rels/workbook.xml.rels':f'<Relationships xmlns="{P}"><Relationship Id="one" Type="{R}/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="two" Type="{R}/worksheet" Target="worksheets/sheet2.xml"/><Relationship Id="ss" Type="{R}/sharedStrings" Target="sharedStrings.xml"/><Relationship Id="st" Type="{R}/styles" Target="styles.xml"/></Relationships>',
        'xl/sharedStrings.xml':f'<sst xmlns="{S}"><si><r><t>Quarter </t></r><r><t>One</t></r></si><si><t>Полный текст</t></si></sst>',
        'xl/styles.xml':f'<styleSheet xmlns="{S}"><numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy-mm-dd"/></numFmts><cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="164"/></cellXfs></styleSheet>',
        'xl/worksheets/sheet1.xml':f'<worksheet xmlns="{S}"><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="inlineStr"><is><t>Revenue</t></is></c></row><row r="2"><c r="A2" s="1"><v>45292.1250000000000</v></c><c r="B2"><f>SUM(1,2)</f><v>3.000000000000001</v></c><c r="C2"><f>NOW()</f></c></row><row r="500"><c r="XFD500" t="b"><v>1</v></c></row></sheetData></worksheet>',
        'xl/worksheets/sheet2.xml':second or f'<worksheet xmlns="{S}"><sheetData><row r="1"><c r="A1" t="s"><v>1</v></c></row></sheetData></worksheet>',
    }


def prepare(raw,name='report.xlsx',budget=1<<20):return json.loads(document_text(raw,name,'application/octet-stream',max_bytes=budget))


def test_xlsx_preserves_all_sheets_sparse_cells_formulas_shared_strings_and_dates():
    data=prepare(package(workbook(date1904=True)))
    assert data['format']=='xlsx' and data['date_system']=='1904'
    assert [s['name'] for s in data['sheets']]==['Sales','Hidden notes']
    assert data['sheets'][1]['state']=='hidden'
    cells={c['cell']:c for c in data['sheets'][0]['cells']}
    assert cells['A1']['value']=='Quarter One'
    assert cells['A2']==dict(cell='A2',type='n',value='45292.1250000000000',number_format=164)
    assert cells['B2']['formula']=='SUM(1,2)' and cells['B2']['cached_value']=='3.000000000000001'
    assert cells['C2']['formula']=='NOW()' and cells['C2']['cached_value'] is None
    assert cells['XFD500']['value']=='1'
    assert data['sheets'][1]['cells'][0]['value']=='Полный текст'
    assert data['number_formats']=={'164':'yyyy-mm-dd'}
    assert data['defined_names']==[dict(name='Revenue',value='Sales!$B$2')]
    assert 'not evaluated' in data['scope']


def test_xlsx_never_uses_preview_row_column_or_cell_character_limits():
    long='Z'*5000
    rows=''.join(f'<row r="{i}"><c r="CW{i}" t="inlineStr"><is><t>{long if i==80 else "row-"+str(i)}</t></is></c></row>' for i in range(1,81))
    data=prepare(package(workbook(second=f'<worksheet xmlns="{S}"><sheetData>{rows}</sheetData></worksheet>')))
    assert len(data['sheets'][1]['cells'])==80
    assert data['sheets'][1]['cells'][-1]==dict(cell='CW80',type='inlineStr',value=long)


def test_xlsx_infers_missing_addresses_without_losing_sparse_row_numbers():
    parts=workbook();parts['xl/worksheets/sheet2.xml']=f'<worksheet xmlns="{S}"><sheetData><row r="8"><c><v>4</v></c><c r="D8"><v>9</v></c><c><v>10</v></c></row></sheetData></worksheet>'
    assert [c['cell'] for c in prepare(package(parts))['sheets'][1]['cells']]==['A8','D8','E8']


@pytest.mark.parametrize('kind',['output','xml','directory'])
def test_complete_document_budget_failure_is_explicit_and_never_returns_a_preview(kind):
    parts=workbook()
    if kind=='output':budget=400
    elif kind=='xml':parts['xl/worksheets/sheet2.xml']=' '*80000;budget=1000
    else:
        for i in range(3000):parts['unused/'+str(i)]=b''
        budget=1<<20
    with pytest.raises(PythonFailure) as caught:prepare(package(parts),budget=budget)
    assert caught.value.code=='chat_attachment_too_large' and caught.value.status==413
    assert 'kept' in caught.value.public_message.lower()


@pytest.mark.parametrize('malformation',['traversal','external','entity','shared','duplicate-cell','broken-xml'])
def test_xlsx_rejects_invalid_or_unresolvable_data_instead_of_silently_omitting_it(malformation):
    parts=workbook()
    if malformation=='traversal':parts['../outside.xml']='<data/>'
    elif malformation=='external':parts['xl/_rels/workbook.xml.rels']=parts['xl/_rels/workbook.xml.rels'].replace('Target="worksheets/sheet2.xml"','Target="https://example.invalid/sheet.xml" TargetMode="External"')
    elif malformation=='entity':parts['xl/sharedStrings.xml']='<!DOCTYPE sst [<!ENTITY item "expanded">]><sst><si><t>&item;</t></si></sst>'
    elif malformation=='shared':parts['xl/worksheets/sheet2.xml']=f'<worksheet xmlns="{S}"><sheetData><row r="1"><c r="A1" t="s"><v>999</v></c></row></sheetData></worksheet>'
    elif malformation=='duplicate-cell':parts['xl/worksheets/sheet2.xml']=f'<worksheet xmlns="{S}"><sheetData><row r="1"><c r="A1"><v>1</v></c><c r="A1"><v>2</v></c></row></sheetData></worksheet>'
    else:parts['xl/worksheets/sheet2.xml']='<worksheet>'
    with pytest.raises(PythonFailure) as caught:prepare(package(parts))
    assert caught.value.code=='chat_document_invalid' and caught.value.status==422


def test_docx_preserves_paragraphs_tables_headers_notes_fields_and_embedded_object_disclosure():
    parts={
        'word/document.xml':f'<w:document xmlns:w="{W}"><w:body><w:p><w:r><w:t>Hello </w:t><w:tab/><w:t>world</w:t><w:br/><w:t>Next line</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Cell 1</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Cell 2</w:t></w:r></w:p></w:tc></w:tr></w:tbl><w:p><w:r><w:instrText> INCLUDETEXT "https://example.invalid/data" </w:instrText><w:t>Saved field value</w:t><w:drawing/></w:r><w:del><w:r><w:delText>Removed text</w:delText></w:r></w:del><w:footnoteReference w:id="1"/></w:p></w:body></w:document>',
        'word/headerCustom.xml':f'<w:hdr xmlns:w="{W}"><w:p><w:r><w:t>Header</w:t></w:r></w:p></w:hdr>',
        'word/footnotes.xml':f'<w:footnotes xmlns:w="{W}"><w:footnote w:id="1"><w:p><w:r><w:t>Complete note</w:t></w:r></w:p></w:footnote></w:footnotes>',
        'word/media/image1.png':b'opaque image never decoded',
        'word/vbaProject.bin':b'opaque macros never executed',
    }
    data=prepare(package(parts),'report.docx');mapped={row['part']:row['blocks'] for row in data['parts']}
    body=mapped['word/document.xml']
    assert body[0]['text']=='Hello \tworld\nNext line'
    assert body[1]['table']==[[[{'text':'Cell 1'}],[{'text':'Cell 2'}]]]
    assert body[2]['field_instructions']==[' INCLUDETEXT "https://example.invalid/data" ']
    assert body[2]['deleted_text']==['Removed text'] and body[2]['embedded_content_not_decoded']
    assert '[footnoteReference:1]' in body[2]['text']
    assert mapped['word/headerCustom.xml']==[{'text':'Header'}]
    assert mapped['word/footnotes.xml']==[{'kind':'footnote','id':'1','blocks':[{'text':'Complete note'}]}]
    assert data['embedded_parts_not_decoded']==['word/media/image1.png']
    assert 'macros are not evaluated' in data['scope']


def test_docx_keeps_text_beyond_preview_limits_and_has_no_partial_success():
    text='full-document-'*10000
    raw=package({'word/document.xml':f'<w:document xmlns:w="{W}"><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>'})
    assert prepare(raw,'report.docx')['parts'][0]['blocks'][0]['text']==text
    with pytest.raises(PythonFailure) as caught:prepare(raw,'report.docx',budget=1000)
    assert caught.value.code=='chat_attachment_too_large'


def test_docx_imported_external_text_is_explicitly_unavailable_and_never_fetched():
    raw=package({'word/document.xml':f'<w:document xmlns:w="{W}"><w:body><w:altChunk w:id="external"/></w:body></w:document>'})
    with pytest.raises(PythonFailure) as caught:prepare(raw,'report.docx')
    assert caught.value.code=='chat_document_invalid'


def test_unknown_opaque_format_is_left_to_the_existing_native_file_attempt():
    assert document_text(b'\x00binary','archive.zip','application/zip',max_bytes=1000) is None
    raw=package({'word/document.xml':f'<w:document xmlns:w="{W}"><w:body><w:p><w:r><w:t>Known by MIME</w:t></w:r></w:p></w:body></w:document>'})
    data=json.loads(document_text(raw,'unknown.bin','application/vnd.openxmlformats-officedocument.wordprocessingml.document',max_bytes=1000))
    assert data['parts'][0]['blocks'][0]['text']=='Known by MIME'


def test_docx_wrapped_table_rows_and_cells_and_nested_tables_are_complete():
    xml=f'<w:document xmlns:w="{W}"><w:body><w:tbl><w:sdt><w:sdtContent><w:tr><w:sdt><w:sdtContent><w:tc><w:p><w:r><w:t>Wrapped cell</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Nested cell</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:tc></w:sdtContent></w:sdt></w:tr></w:sdtContent></w:sdt></w:tbl></w:body></w:document>'
    data=prepare(package({'word/document.xml':xml}),'wrapped.docx')
    assert data['parts'][0]['blocks']==[{'table':[[[{'text':'Wrapped cell'},{'table':[[[{'text':'Nested cell'}]]]}]]]}]


def test_document_xml_depth_and_node_work_limits_stop_before_partial_success(monkeypatch):
    from spl.personal import chat_documents
    raw=package(workbook())
    monkeypatch.setattr(chat_documents,'MAX_XML_NODES',3)
    with pytest.raises(PythonFailure) as caught:prepare(raw)
    assert caught.value.code=='chat_attachment_too_large'
    monkeypatch.setattr(chat_documents,'MAX_XML_NODES',500000)
    xml=f'<w:document xmlns:w="{W}">'+('<w:body>'*130)+('<w:p><w:r><w:t>deep</w:t></w:r></w:p>')+('</w:body>'*130)+'</w:document>'
    with pytest.raises(PythonFailure) as caught:prepare(package({'word/document.xml':xml}),'deep.docx')
    assert caught.value.code=='chat_attachment_too_large'


@pytest.mark.parametrize('name,xml',[('xl/worksheets/sheet2.xml','<other/>'),('xl/workbook.xml','<other/>'),('xl/sharedStrings.xml','<other/>'),('xl/styles.xml','<other/>')])
def test_xlsx_does_not_claim_complete_data_for_a_wrong_xml_part_kind(name,xml):
    parts=workbook();parts[name]=xml
    with pytest.raises(PythonFailure) as caught:prepare(package(parts))
    assert caught.value.code=='chat_document_invalid'


def test_xlsx_phonetic_annotations_are_preserved_separately_from_the_actual_cell_value():
    parts=workbook();parts['xl/sharedStrings.xml']=f'<sst xmlns="{S}"><si><r><t>Actual </t></r><r><t>value</t></r><rPh sb="0" eb="1"><t>phonetic hint</t></rPh></si><si><t>Other</t></si></sst>'
    cell=prepare(package(parts))['sheets'][0]['cells'][0]
    assert cell['value']=='Actual value'
    assert cell['phonetic_annotations']==[{'text':'phonetic hint','sb':'0','eb':'1'}]


def test_utf16_xml_entity_declarations_are_never_expanded():
    parts=workbook();parts['xl/sharedStrings.xml']='<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE sst [<!ENTITY item "expanded">]><sst><si><t>&item;</t></si></sst>'.encode('utf-16')
    with pytest.raises(PythonFailure) as caught:prepare(package(parts))
    assert caught.value.code=='chat_document_invalid'
