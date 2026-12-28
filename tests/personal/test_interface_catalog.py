"""The locale sources and shipped immutable client module cannot diverge."""
import json
from pathlib import Path
import re
import runpy

from .test_chat_ui2 import js

ROOT=Path(__file__).resolve().parents[2]
CLIENT=ROOT/'src/spl/personal/console/local'
SOURCE=ROOT/'tools/interface-languages'


def test_generated_assets():
    build=runpy.run_path(str(ROOT/'tools/build_interface_catalog.py'))
    assert build['render']()==(CLIENT/'interface-catalog.js').read_text()
    dictionary=json.loads((SOURCE/'interface.ru.json').read_text())['strings']
    files=[f for f in CLIENT.glob('*.js') if f.name!='interface-catalog.js']
    keys={m[1] for f in files for m in re.findall(r"""\b(?:ui|interfaceText)\((['"])([^'"\n]+)\1(?:,|\))""",f.read_text())}
    assert len(keys)>1500
    assert not keys-dictionary.keys()
    assert all(not re.search('[<>&"]',text) for text in dictionary.values())
    en=json.loads((SOURCE/'studio.en.json').read_text())
    ru=json.loads((SOURCE/'studio.ru.json').read_text())
    assert not en.keys() ^ ru.keys()
    assert [k for k in en if en[k]==ru[k]]==['chat.serviceLabel']
    for key,text in en.items():
        assert sorted(re.findall(r'\{\w+\}',text))==sorted(re.findall(r'\{\w+\}',ru[key])),key


def test_interface_language_changes_bindings_without_changing_user_fields():
    js(r'''
    const assert=(await import('node:assert/strict')).default;
    const {ui,setInterfaceLanguage}=await import(ROOT_URI+'/ui-copy.js');
    const {t}=await import(ROOT_URI+'/studio-messages.js');
    const {bindingOptions}=await import(ROOT_URI+'/process-inputs.js');
    globalThis.document={documentElement:{lang:'en'}};
    const graph={fields:[{id:'incoming',label:'Save'}],steps:[]};
    setInterfaceLanguage('ru');
    assert.equal(t('process.takeFrom'),'Взять значение из');
    assert.deepEqual(bindingOptions(graph,'demo'),[['value','Ввести значение'],['field:incoming','Вход · Save']]);
    assert.equal(ui('Proxy'),'Прокси');
    setInterfaceLanguage('es-MX',{'Enter a value':'Escribir valor','Take value from':'Tomar de','Save':'Guardar'});
    assert.equal(t('process.takeFrom'),'Tomar de');
    assert.deepEqual(bindingOptions(graph,'demo'),[['value','Escribir valor'],['field:incoming','Input · Save']]);
    setInterfaceLanguage('en');
    assert.equal(t('process.takeFrom'),'Take value from');
    ''')
