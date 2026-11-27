/** Public Console routes on an owned live UX stack; no mutation fixtures. */
import fs from 'node:fs/promises';
import assert from 'node:assert/strict';
import {browser, consolePage, session} from '../../../qa/repro/ui_support.mjs';
import {sampleRoutes, detail} from '../../../qa/repro/console_routes.mjs';

const out=process.env.SPL_DENSITY_OUT;
assert.ok(out,'Use an explicit evidence directory');
await fs.mkdir(out,{recursive:true});
const axe=await fs.readFile(process.env.SPL_AXE_MODULE,'utf8');
const b=await browser(), checks=[], errors=[];
let p;
try {
  p=await consolePage(b,1440,{locale:'ru-RU'});
  const routes=await sampleRoutes(p);
  await p.close();
  for(const locale of ['ru-RU','de-DE'])for(const [width,height] of [[768,1024],[1440,900]]) {
    const context=await b.newContext({locale,viewport:{width,height},hasTouch:width===768,storageState:b.__qaStorage});
    await context.addInitScript(entries=>{for(const[k,v]of entries)sessionStorage.setItem(k,v);},b.__qaSession);
    p=await context.newPage();p.on('pageerror',e=>errors.push(String(e)));
    for(const theme of ['light','dark'])for(const [name,hash] of [['overview','overview'],['runs','runs'],['run-detail',routes.run],['workers','workers'],['registry','registry']]) {
      await p.evaluate(()=>document.querySelector('#route-title')?.blur());
      const destination=session.console+'#'+hash;
      if(p.url()===destination)await p.reload();else await p.goto(destination);
      await p.waitForFunction(()=>document.activeElement===document.querySelector('#route-title'));
      await p.waitForFunction(()=>document.querySelector('[data-truth-axis="freshness"]')?.dataset.truthState==='current');
      if(name==='run-detail')await p.getByText('Loading stdout / stderr',{exact:true}).waitFor({state:'hidden'});
      await p.evaluate(t=>{document.documentElement.dataset.theme=t;scrollTo(0,0);},theme);
      await p.waitForFunction(()=>document.getAnimations().filter(a=>a.constructor.name==='CSSTransition').every(a=>a.playState!=='running'),null,{timeout:3000});
      await p.evaluate(axe);
      const result=await p.evaluate(async()=>{
        const visible=e=>e.checkVisibility()&&e.getBoundingClientRect().width>0;
        const rect=e=>{if(!e)return null;const r=e.getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height,bottom:r.bottom};};
        return {
          coarse:matchMedia('(pointer:coarse)').matches,
          controls:[...document.querySelectorAll('button,.button,.ghost-button,.icon-button,.task-section-nav a,input:not([type=checkbox]):not([type=radio]),select,summary')].filter(visible).map(e=>({text:(e.getAttribute('aria-label')||e.textContent||e.name).trim().slice(0,80),disclosure:e.tagName==='SUMMARY',...rect(e),weight:Number(getComputedStyle(e).fontWeight)})),
          primary:[...document.querySelectorAll('.button.primary')].filter(visible).map(e=>e.textContent.trim()),
          badges:[...document.querySelectorAll('.status-pill,.scope-list>span')].filter(visible).map(e=>({height:e.getBoundingClientRect().height,weight:Number(getComputedStyle(e).fontWeight),font:Number.parseFloat(getComputedStyle(e).fontSize)})),
          rows:[...document.querySelectorAll('.runs-table-region tbody tr')].filter(visible).map(rect),
          header:rect(document.querySelector('.topbar')),
          overflow:document.documentElement.scrollWidth>innerWidth,
          overflowElements:[...document.querySelectorAll('body *')].filter(e=>e.checkVisibility()&&e.getBoundingClientRect().right>innerWidth+1).map(e=>({tag:e.tagName,cls:e.className,width:e.getBoundingClientRect().width})).slice(0,25),
          signout:[...document.querySelectorAll('.topbar-signout,.topbar-signout>span')].map(e=>({tag:e.tagName,fg:getComputedStyle(e).color,bg:getComputedStyle(e).backgroundColor})),
          axe:(await axe.run(document,{runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa']}})).violations.filter(v=>['critical','serious'].includes(v.impact)).map(v=>({id:v.id,targets:v.nodes.map(n=>n.target)}))
        };
      });
      checks.push({locale,width,height,theme,name,...result});
      
      await fs.writeFile(out+'/progress.json',JSON.stringify({checks,errors},null,2));
    }
    await context.close();
  }
  p=await consolePage(b,1440,{locale:'ru-RU'});
  await p.evaluate(()=>document.querySelector('#route-title')?.blur());await p.goto(session.console+'#runs');
  const row=p.locator('.runs-table-region tbody tr[data-route-href]').first();await row.waitFor();await row.focus();await p.keyboard.press('Enter');
  await p.waitForURL(/#run:/);await p.waitForFunction(()=>document.activeElement===document.querySelector('#route-title'));
  assert.notEqual(await p.locator('#route-title').evaluate(e=>getComputedStyle(e).outlineStyle),'none','Keyboard route heading keeps a visible focus indicator');
  await p.locator('.side-nav a[data-route="runs"]').click();await p.waitForURL(/#runs$/);
  await p.getByRole('heading',{name:'Runs',exact:true}).click();
  assert.equal(await p.locator('#route-title').evaluate(e=>getComputedStyle(e).outlineStyle),'none','Pointer route heading has no focus frame');
  const summary=p.locator('.snapshot-freshness>summary');await summary.focus();await p.keyboard.press('Enter');
  assert.equal(await summary.evaluate(e=>e.parentElement.open),true);await p.keyboard.press('Enter');assert.equal(await summary.evaluate(e=>e.parentElement.open),false);
  const keyboard={rowEnterOpensExactRun:true,keyboardHeadingFocusVisible:true,pointerHeadingFocusHidden:true,nativeDisclosureEnter:true};
  const failures=checks.filter(c=>c.axe.length||c.overflow||c.primary.length>1||c.controls.some(x=>x.height<(c.coarse?43.9:31.9)||(!c.coarse&&!x.disclosure&&x.height>36.1)||x.weight>500)||!c.coarse&&c.header.height>56.1||c.badges.some(x=>x.weight>500||x.font<13)||!c.coarse&&c.name==='runs'&&c.rows.some(x=>x.height>80));
  await fs.writeFile(out+'/console-density.json',JSON.stringify({scope:'Real loopback Console API and seeded SDK runs. No Personal execution or model preparation.',checks,keyboard,errors,failures},null,2)+'\n');
  console.log(JSON.stringify({checks:checks.length,errors:errors.length,failures:failures.map(c=>({name:c.name,width:c.width,theme:c.theme,locale:c.locale,axe:c.axe,overflow:c.overflow,primary:c.primary,header:c.header,controls:c.controls.filter(x=>x.height<(c.coarse?43.9:31.9)||(!c.coarse&&x.height>36.1)||x.weight>500)}))}));
  assert.deepEqual(errors,[]);assert.equal(failures.length,0,'Console density, hierarchy and accessibility');
} finally {await b.close();}
