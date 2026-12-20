"""Personal language packs affect authored UI text, never conversations or model instructions."""
from types import SimpleNamespace
import pytest
from spl.personal.experience import Experience
from spl.personal.interface_languages import languages
from spl.personal.local_python.service import PythonFailure
from .test_chat_ui2 import js

PACK = {"version": 1, "locale": "es-MX", "strings": {"Home": "Inicio", "Count {n}": "Total {n}"}}


def test_default_and_switch_preserve_all_other_preferences(store):
    experience = Experience(SimpleNamespace(store=store))
    previous = experience.preferences({"theme": "light", "model_view": "table"})
    assert languages(store) == {"selected": "en", "installed": [], "strings": {}}
    for code in ("ru", "en", "ru"):
        languages(store, {"select": code})
        assert languages(store)["selected"] == code
        assert experience.preferences() == previous


def test_install_replace_deactivate_and_reactivate(store):
    assert languages(store, {"install": PACK})["strings"] == PACK["strings"]
    assert languages(store, {"select": "ru"})["strings"] == {}
    assert languages(store, {"select": "es-MX"})["strings"] == PACK["strings"]
    changed = dict(PACK, strings={"Settings": "Ajustes"})
    assert languages(store, {"install": changed}) == {
        "installed": ["es-MX"], "selected": "es-MX", "strings": changed["strings"]}
    assert languages(store, {"select": "en"})["strings"] == {}


@pytest.mark.parametrize("change", [
    {}, {"select": []}, {"select": "fr"}, {"select": "en", "extra": True}, {"install": []},
    *[{"install": dict(PACK, locale=code)} for code in ("ru", "en-GB", "fr/it", "ES", "x", [], None)],
    *[{"install": dict(PACK, strings=values)} for values in (
        {}, [], {"Home": ""}, {"Home": 2}, {"Home": "<script>"}, {"Home": 'a"b'},
        {"Home": "x\n"}, {"Home": "a\u202eb"}, {"Home": "x"*4097}, {"__proto__": "a"},
        {"Count {n}": "Total"}, {"Count": "Total {n}"}, {"Count {n}": "Total {n} {n}"},
        {str(n): "x"*4096 for n in range(99)})],
    {"install": dict(PACK, version=True)}, {"install": dict(PACK, script="unsafe")},
])
def test_invalid_input_preserves_last_good_catalog(store, change):
    before = languages(store, {"install": PACK})
    with pytest.raises(PythonFailure):
        languages(store, change)
    assert languages(store) == before


def test_controls_and_authored_text_use_interface_locale_even_in_foreign_chat():
    js(r"""
    const assert=(await import('node:assert/strict')).default;
    const {setInterfaceLanguage,ui}=await import(ROOT_URI+'/ui-copy.js');
    const {t,withDialogue}=await import(ROOT_URI+'/studio-messages.js');
    const {usageText}=await import(ROOT_URI+'/usage-i18n.js');
    const {questionCard,say}=await import(ROOT_URI+'/chat-question.js');
    const {HomeActions}=await import(ROOT_URI+'/home-actions.js');
    globalThis.document={documentElement:{lang:'ru'}};
    const c={dialogue:{response_language:'ru',explicit:true}};
    const m={approval_run:{pending:{id:'q',kind:'question',question:'Какой файл?'}}};
    const before=JSON.stringify([c,m]);
    setInterfaceLanguage('en');
    assert.equal(ui('Settings'),'Settings');
    assert.equal(withDialogue(c,()=>t('solve.yes')),'Yes');
    assert.match(questionCard(m,{current:c}),/Your answer is needed/);
    assert.match(questionCard(m,{current:c}),/lang="ru">Какой файл/);
    assert.equal(say(c,true,false),false);
    setInterfaceLanguage('ru');
    assert.equal(ui('Settings'),'Настройки');
    assert.equal(withDialogue({dialogue:{response_language:'en'}},()=>t('solve.yes')),'Да');
    setInterfaceLanguage('es-MX',{'Home':'Inicio','Yes':'Sí','Count {n}':'Total {n}','Send':'Enviar'});
    assert.equal(ui('Home'),'Inicio');
    assert.equal(ui('Settings'),'Settings');
    assert.equal(t('solve.yes'),'Sí');
    assert.equal(say(c,'Отправить','Send'),'Enviar');
    assert.equal(usageText('count','Count {n}',{n:3}),'Total 3');
    const home=Object.create(HomeActions.prototype);
    home.item=action=>action;
    assert.equal(home.title({kind:'process',title:'Home'}),'Home');
    assert.equal(JSON.stringify([c,m]),before);
    setInterfaceLanguage('en');
    assert.equal(ui('Home'),'Home');
    """)


def test_late_language_response_cannot_change_another_session():
    js(r"""
    const assert=(await import('node:assert/strict')).default;
    globalThis.document={documentElement:{lang:'ru'}};
    const {LanguageSettings}=await import(ROOT_URI+'/language-settings.js');
    let resolve;
    const settings=new LanguageSettings({call:()=>new Promise(r=>resolve=r)},()=>{});
    const result=settings.restore();
    settings.reset();
    resolve({selected:'ru',installed:[],strings:{}});
    await result;
    assert.equal(document.documentElement.lang,'en');
    """)


def test_interface_pack_does_not_enter_new_chat_or_change_its_language_hint():
    js(r"""
    const assert=(await import('node:assert/strict')).default;
    const {setInterfaceLanguage}=await import(ROOT_URI+'/ui-copy.js');
    const {ChatScreen}=await import(ROOT_URI+'/chat.js');
    globalThis.document={documentElement:{}};
    globalThis.FormData=class {constructor(form){return new Map(Object.entries(form))}};
    const screen=Object.create(ChatScreen.prototype);
    const requests=[];
    Object.assign(screen,{agents:[],newDraft:{},seq:1,h:{owner:()=>1,owns:()=>false},
      client:{call:async(path,r)=>{assert.equal(path,'/chats');requests.push(r.body);return {id:'c'}}}});
    const draft={backend:'remote',task_mode:'on',model:'example',provider:'remote',system_prompt:'Owner text'};
    for(const browser of ['ru-RU','en-US']){
      Object.defineProperty(globalThis,'navigator',{configurable:true,value:{language:browser}});
      requests.length=0;
      for(const code of ['en','ru','es-MX']){
        setInterfaceLanguage(code,code==='es-MX'?{'Owner text':'not part of the request'}:{});
        await screen.create(draft);
      }
      assert.equal(requests[0].locale,browser.split('-')[0]);
      assert.equal(requests[0].system_prompt,'Owner text');
      assert.deepEqual(requests[1],requests[0]);
      assert.deepEqual(requests[2],requests[0]);
    }
    """)
