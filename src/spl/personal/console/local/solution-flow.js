import {ui as interfaceText} from './ui-copy.js';
import { escapeText as e } from './client.js';
import { defaultInputs, inputFields, parseArgument } from './inputs.js';

function example(s,b) {
  const q=s.criteria(b);
  if(q.checkText!==q.text){
    try{
      const cases=JSON.parse(q.text),first=cases.find(c=>c.expected.kind==='success');
      q.checkInput={...defaultInputs(b.saved.manifest.manifest.input_schema),...(first?.input||{})};
      q.checkExpected=JSON.stringify(first?.expected.output??{});q.checkRaw={};q.checkErrors={};q.checkText=q.text;
    }catch{q.checkErrors={json:'Check the test cases in Advanced.'};}
  }
  return q;
}
export function checkInput(s,target){
  if(target.dataset?.checkArgument===undefined&&target.id!=='check-expected')return false;
  const b=s.edit;if(!s.current(b)||!b.saved)return true;
  const q=example(s,b);if(b.dirty||b.pending||b.busy||q.pending||q.busy)return true;
  if(target.id==='check-expected')q.checkExpected=target.value;
  else{
    const name=target.dataset.checkArgument,spec=b.saved.manifest.manifest.input_schema.properties?.[name]||{};
    q.checkRaw[name]=target.value;
    try{const value=parseArgument(target.value,spec);if(value===undefined)delete q.checkInput[name];else q.checkInput[name]=value;delete q.checkErrors[name];}
    catch{q.checkErrors[name]='Enter a value matching this type.';}
  }
  try{
    const cases=JSON.parse(q.text),first=cases.find(c=>c.expected.kind==='success');
    const output=JSON.parse(q.checkExpected);delete q.checkErrors.output;
    if(!first)throw new Error('No success case');
    first.input=q.checkInput;first.expected.output=output;
    q.text=JSON.stringify(cases,null,2);q.checkText=q.text;q.dirty=true;
  }catch{q.checkErrors.output='Enter a valid JSON result.';}
  return true;
}
export function checksView(s,b){
  const q=example(s,b),v=b.saved,disabled=b.dirty||b.pending||b.busy||q.pending||q.busy||v.archived;
  const schema=v.manifest.manifest.input_schema;
  const fields=inputFields(schema,q.checkInput,q.checkErrors,'check-input',q.checkRaw).replaceAll('data-argument=','data-check-argument=');
  let action=q.pending?`<button class="button primary" data-solution-action="suite-save">${interfaceText("Check previous save")}</button>`:!q.suite||q.dirty?`<button class="button primary" data-solution-action="suite-save" ${disabled||Object.keys(q.checkErrors||{}).length?'disabled':''}>${interfaceText("Save tests")}</button>`:v.state==='tested'?`<button class="button primary" data-solution-action="s85-approve" ${disabled||!v.capabilities.approve?'disabled':''}>${interfaceText("Approve solution")}</button>`:v.state==='approved'?`<a class="button primary" href="#home">${interfaceText("Use on Home")}</a>`:v.environment?.available?`<button class="button primary" data-solution-action="s85-test" ${disabled||!v.capabilities.test?'disabled':''}>${interfaceText("Run tests")}</button>`:`<a class="button primary" href="#settings/diagnostics">${interfaceText("Set up execution")}</a>`;
  if(b.dirty||b.pending||b.busy)action=action.replace('button primary','button secondary');
  const message=v.state==='approved'?'Ready to use.':v.state==='tested'?'Tests passed. Approve this version before using it.':!v.environment?.available?'An execution environment must be prepared before tests can run.':'Save an example, then run its tests.';
  return `<section class="local-card"><h2>${interfaceText("Check your solution")}</h2><p>${message}</p><div class="local-form"><fieldset class="personal-example" ${disabled?'disabled':''}><legend>${interfaceText("Example inputs")}</legend>${fields}</fieldset><label for="check-expected">${interfaceText("Expected result (JSON)")}<textarea id="check-expected" rows="2" placeholder='{"value": 4}' ${disabled?'disabled':''}>${e(q.checkExpected||'')}</textarea></label>${q.checkErrors?.output?`<p role="alert">${e(q.checkErrors.output)}</p>`:''}<div class="local-actions">${action}</div>${q.message?`<p role="status">${e(q.message)}</p>`:''}</div></section>`;
}
