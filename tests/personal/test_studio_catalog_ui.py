"""Studio browsing keeps an explicit view and rejects stale reads without mutations."""
import json
import os
from pathlib import Path
import subprocess

from .test_local_python import python_service


ROOT = Path(__file__).parents[2] / 'src/spl/personal/console/local'


def node(body):
    subprocess.run([os.environ['SPL_NODE'], '--input-type=module', '-e',
                    'import assert from "node:assert/strict";\n'
                    'import {StudioPresets} from '+json.dumps((ROOT/'studio-presets.js').as_uri())+';\n'
                    + HARNESS + '\n' + body], check=True, capture_output=True, text=True)


HARNESS = r'''
globalThis.document={documentElement:{lang:'en'},visibilityState:'visible',querySelector:()=>null,querySelectorAll:()=>[]};
globalThis.location={hash:'#studio'};
const navigations=[];
globalThis.history={replaceState:(_a,_b,url)=>{navigations.push(['replace',url]);location.hash=url;},pushState:(_a,_b,url)=>{navigations.push(['push',url]);location.hash=url;}};
const copy=x=>structuredClone(x),deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b});return {promise,resolve,reject};};
const card=(id,archived=false)=>({id,name:'Preset '+id,description:'Kept configuration',tags:['sample'],position:1,revision:3,config_version:2,pinned:false,archived,config:{kind:'text',profile:'auto',fields:[],prompt:'Review only',settings:{max_tokens:128},budgets:{seconds:30,tokens:256,calls:1}}});
let owner=1,renders=0,read=async()=>({items:[],has_more:false}),calls=[];
const client={isSessionLoss:()=>false,call:async(path,request={})=>{
 calls.push({path,request:copy(request)});
 if(path==='/experience/home')return {revision:1,actions:[]};
 if(path==='/local-ai/tasks')return [{id:'chat',ready_profiles:['exact']}];
 if(path.startsWith('/studio/presets?'))return read(new URLSearchParams(path.split('?')[1]));
 if(path==='/functions?versions=all'||path==='/agents?versions=all'||path==='/native-schedules'||path.startsWith('/studio/runs?'))return [];
 if(path.startsWith('/studio/drafts/'))return {revision:0,value:null};
 if(path.startsWith('/studio/presets/'))return card(path.split('/')[3],true);
 throw Error('Unexpected '+path);
}};
const hooks={owner:()=>owner,owns:o=>o===owner,render:()=>renders++,route:()=>location.hash.slice(1).split('?')[0]};
const screen=()=>new StudioPresets({client,h:hooks});
const listCalls=()=>calls.filter(c=>c.path.startsWith('/studio/presets?'));
const writes=()=>calls.filter(c=>c.request.method&&c.request.method!=='GET');
'''


def test_explicit_views_have_distinct_empty_and_filter_states():
    node(r'''
const s=screen();await s.enter();let html=s.page();
assert.match(html,/>Presets<\/a>/);assert.match(html,/>Archived<\/a>/);assert.doesNotMatch(html,/Manage Studio/);assert.match(html,/No presets yet/);assert.match(html,/aria-current="page">Presets/);
location.hash='#studio?view=archived';await s.enter();html=s.page();
assert.match(html,/aria-current="page">Archived/);assert.match(html,/No archived presets/);assert.match(html,/Back to Presets/);assert.doesNotMatch(html,/No presets yet|No presets match/);
location.hash='#studio?view=archived&q=absent&collection=my';await s.enter();html=s.page();
assert.match(html,/No presets match these filters in this view/);assert.match(html,/Search presets: absent/);assert.match(html,/Collection: My presets/);assert.match(html,/Clear filters/);assert.doesNotMatch(html,/No archived presets/);
await s.action('clear-filters');assert.equal(s.archived,true);assert.equal(location.hash,'#studio?view=archived');assert.equal(s.scope,'all');assert.equal(s.query,'');assert.equal(writes().length,0);s.retire();
''')


def test_reload_back_forward_and_pagination_are_read_only_url_state():
    node(r'''
read=async p=>({items:[card(p.get('archived')+'-'+p.get('offset'),p.get('archived')==='1')],has_more:true});
const s=screen();location.hash='#studio?view=archived&q=alpha+beta&collection=my&page=3';await s.enter();
assert.equal(s.archived,true);assert.equal(s.query,'alpha beta');assert.equal(s.scope,'my');assert.equal(s.offset,48);
const p=new URLSearchParams(listCalls().at(-1).path.split('?')[1]);assert.equal(p.get('offset'),'48');assert.equal(p.get('limit'),'24');assert.equal(p.get('archived'),'1');assert.equal(p.get('scope'),'my');
assert.match(s.page(),/Page 3/);assert.match(s.page(),/page=2/);assert.match(s.page(),/page=4/);assert.match(s.page(),/view=archived/);
s.selected.add(s.items[0].id);location.hash='#studio?q=alpha+beta&collection=my';await s.enter();assert.equal(s.offset,0);assert.equal(s.selected.size,0);assert.equal(s.archived,false);
location.hash='#studio?view=archived&q=alpha+beta&collection=my&page=3';await s.enter();assert.equal(s.offset,48);assert.equal(s.items[0].id,'1-48');
const fresh=screen();await fresh.enter();assert.equal(fresh.catalogReturn,s.catalogReturn);assert.equal(fresh.items[0].id,s.items[0].id);assert.equal(writes().length,0);s.retire();fresh.retire();
''')


def test_card_and_editor_return_preserve_view_filters_page_after_reload():
    node(r'''
read=async()=>({items:[card('saved',true)],has_more:false});const s=screen();location.hash='#studio?view=archived&q=kept&collection=my&page=2';await s.enter();
const route=s.cardRoute('saved');assert.match(route,/return=/);location.hash='#'+route;const fresh=screen();await fresh.enter();
assert.equal(fresh.catalogReturn,'studio?view=archived&q=kept&collection=my&page=2');assert.match(fresh.page(),/href="#studio\?view=archived&amp;q=kept&amp;collection=my&amp;page=2"/);assert.match(fresh.cardRoute('saved',true),/return=/);assert.match(fresh.savedRoute(card('saved')),/return=/);
assert.equal(writes().length,0);fresh.retire();s.retire();
''')


def test_loading_and_failure_never_claim_empty_and_retry_reads_same_view():
    node(r'''
const pending=deferred();read=()=>pending.promise;location.hash='#studio?view=archived';const s=screen(),enter=s.enter();
await new Promise(resolve=>setImmediate(resolve));let html=s.page();assert.match(html,/aria-current="page">Archived/);assert.match(html,/Loading presets/);assert.doesNotMatch(html,/No archived presets|No presets yet/);
pending.reject({publicMessage:'Connection is offline.'});await enter;html=s.page();assert.match(html,/Connection is offline/);assert.match(html,/data-sp="retry-list"/);assert.doesNotMatch(html,/No archived presets|No presets yet/);
read=async p=>{assert.equal(p.get('archived'),'1');return {items:[card('kept',true)],has_more:false}};await s.action('retry-list');html=s.page();assert.match(html,/Preset kept/);assert.doesNotMatch(html,/Connection is offline/);assert.equal(writes().length,0);s.retire();
''')


def test_delayed_archive_success_and_failure_cannot_replace_current_presets():
    node(r'''
for(const reject of [false,true]){
 const delayed=deferred();read=p=>p.get('archived')==='1'?delayed.promise:Promise.resolve({items:[card('active')],has_more:false});
 const s=screen();location.hash='#studio?view=archived';const old=s.enter();await new Promise(resolve=>setImmediate(resolve));location.hash='#studio';await s.enter();
 if(reject)delayed.reject({publicMessage:'Old archive failure'});else delayed.resolve({items:[card('archived',true)],has_more:false});await old;
 assert.equal(s.archived,false);assert.deepEqual(s.items.map(c=>c.id),['active']);assert.equal(s.listError,'');assert.equal(s.error,'');assert.equal(s.loading,false);assert.equal(s.listLoading,false);s.retire();
}
assert.equal(writes().length,0);
''')


def test_delayed_search_is_invalidated_before_debounce_and_owner_loss():
    node(r'''
const delayed=deferred();read=p=>p.get('q')==='old'?delayed.promise:Promise.resolve({items:[card('new')],has_more:false});
const s=screen();s.query='old';const old=s.loadList();s.input({dataset:{spSearch:''},value:'new'});delayed.resolve({items:[card('stale')],has_more:false});await old;
assert.deepEqual(s.items,[]);await new Promise(resolve=>setTimeout(resolve,230));assert.deepEqual(s.items.map(c=>c.id),['new']);assert.equal(location.hash,'#studio?q=new');
const lost=deferred();read=()=>lost.promise;const pending=s.loadList();owner++;lost.resolve({items:[card('other-owner')],has_more:false});await pending;assert.deepEqual(s.items.map(c=>c.id),['new']);s.retire();
''')


def test_selection_count_and_export_cannot_keep_hidden_filtered_cards():
    node(r'''
read=async()=>({items:[card('one'),card('two')],has_more:false});const s=screen();await s.enter();
s.input({dataset:{spSelected:'one'},checked:true});assert.equal(s.selected.size,1);assert.match(s.page(),/data-sp-selection>1 selected/);
await s.changeCatalog({scope:'my',offset:0});assert.equal(s.selected.size,0);assert.match(s.page(),/data-sp-selection>0 selected/);assert.match(s.page(),/data-sp="export-selected"[^>]*disabled/);
s.selected.add('one');s.offset=24;location.hash='#studio?view=archived&collection=my';await s.enter();assert.equal(s.offset,0);assert.equal(s.selected.size,0);assert.equal(writes().length,0);s.retire();
''')


def test_out_of_range_page_returns_to_first_page_without_false_empty():
    node(r'''
read=async p=>({items:p.get('offset')==='0'?[card('kept')]:[],has_more:false});location.hash='#studio?view=archived&page=999';const s=screen();await s.enter();
assert.equal(s.offset,0);assert.equal(location.hash,'#studio?view=archived');assert.equal(listCalls().length,2);assert.match(s.page(),/Preset kept/);assert.doesNotMatch(s.page(),/No archived presets/);s.retire();
''')


def test_archived_card_restore_uses_existing_cas_without_view_or_home_mutation():
    node(r'''
let archived=card('restore',true),other=card('other',true);const before=copy(archived),homeBefore={revision:1,actions:[]};
read=async()=>({items:[archived,other].filter(c=>c.archived),has_more:false});
const original=client.call;client.call=async(path,request={})=>{
 if(path==='/studio/presets/restore')return copy(archived);
 if(path==='/studio/presets/restore/presentation'){calls.push({path,request:copy(request)});assert.deepEqual(request.body,{expected_revision:3,action:'restore'});archived={...archived,archived:false,revision:4};return copy(archived);}
 return original(path,request);
};
const s=screen();location.hash='#studio?view=archived';await s.enter();let html=s.page();assert.match(html,/class="local-badge">Archived/);assert.equal((html.match(/id="sp-action-restore-restore"/g)||[]).length,1);assert.match(html,/data-sp="restore"/);s.selected.add('restore');
await s.action('restore','restore');assert.equal(s.archived,true);assert.equal(location.hash,'#studio?view=archived');assert.deepEqual(s.items.map(c=>c.id),['other']);assert.equal(s.selected.size,0);assert.deepEqual(archived.config,before.config);assert.deepEqual(s.homeState,homeBefore);assert.equal(writes().length,1);assert.equal(writes()[0].path,'/studio/presets/restore/presentation');s.retire();
''')


def test_invalid_page_scope_and_return_cannot_create_hidden_navigation():
    node(r'''
read=async()=>({items:[card('saved')],has_more:false});const s=screen();location.hash='#studio?view=unknown&collection=hidden&page=1e30';await s.enter();assert.equal(s.archived,false);assert.equal(s.scope,'all');assert.equal(s.offset,0);
location.hash='#studio/preset/saved?return=https%3A%2F%2Fexample.org';const fresh=screen();await fresh.enter();assert.equal(fresh.catalogReturn,'studio');assert.doesNotMatch(fresh.page(),/href="https:/);assert.equal(writes().length,0);s.retire();fresh.retire();
''')


def test_archived_pagination_and_restore_keep_configs_and_other_presets(python_service):
    from copy import deepcopy
    from .test_studio_presets import text_config

    service = python_service.service
    studio = service.studio
    cards = []
    for index in range(27):
        saved = studio.save({'name':f'Archive sample {index:02}', 'config':text_config()})
        cards.append(studio.presentation(saved['id'], {'expected_revision':saved['revision'], 'action':'archive'}))
    active = studio.save({'name':'Active sample', 'config':text_config()})
    before = deepcopy(cards[0])
    first = studio.list(query='Archive sample', scope='my', archived=True, limit=24)
    second = studio.list(query='Archive sample', scope='my', archived=True, offset=24, limit=24)
    assert len(first['items']) == 24 and first['has_more']
    assert len(second['items']) == 3 and not second['has_more']
    assert {item['id'] for item in first['items']}.isdisjoint(item['id'] for item in second['items'])
    assert {item['id'] for item in first['items']+second['items']} == {item['id'] for item in cards}
    assert studio.get(cards[0]['id']) == before
    restored = studio.presentation(before['id'], {'expected_revision':before['revision'], 'action':'restore'})
    assert not restored['archived'] and restored['config'] == before['config']
    assert restored['config_version'] == before['config_version']
    assert studio.get(cards[1]['id']) == cards[1]
    assert studio.get(active['id']) == active
    assert {row['id'] for row in studio.list(query='Archive sample', scope='my')['items']} == {before['id']}
