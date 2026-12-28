"""The chat submit row must never capture the controls above it."""
import re

import pytest
from skill_recovery import opened, new_id, expect, runs


def check_access(p,width):
    form=p.locator("#chat-create")
    field=p.locator("#chat-backend" if width==375 else "#chat-kind")
    button=form.locator(":scope > button")
    expect(field).to_be_enabled()
    expect(field).to_have_accessible_name(re.compile(r"\S"))
    expect(button).to_have_accessible_name(re.compile(r"\S"))
    # Vary only the layout state. Restore the actual availability before input.
    facts=form.evaluate("""form=>{
        const panel=form.closest('.chat-create-panel'),submit=form.querySelector(':scope>button');
        const initial=submit.disabled,top=panel.scrollTop,result=[];
        try{
          for(const disabled of [true,false]){
            submit.disabled=disabled;
            for(const position of [0,.5,1]){
              panel.scrollTop=(panel.scrollHeight-panel.clientHeight)*position;
              const box=submit.getBoundingClientRect();
              const clear=Array.from(form.querySelectorAll('select'),s=>{
                const r=s.getBoundingClientRect();
                return r.bottom<=box.top || r.top>=box.bottom;
              }).every(Boolean);
              result.push([disabled,position,clear]);
            }
          }
        }finally{submit.disabled=initial;panel.scrollTop=top;}
        return result;
    }""")
    assert all(clear for _,_,clear in facts),facts
    field.scroll_into_view_if_needed()
    assert field.evaluate("""e=>{
        const r=e.getBoundingClientRect(),x=r.x+r.width/2;
        return [r.top+3,r.y+r.height/2,r.bottom-3].every(y=>e.contains(document.elementFromPoint(x,y)));
    }""")
    field.evaluate("e=>e.addEventListener('click',()=>e.dataset.activated='yes',{once:true})")
    field.tap() if width==375 else field.click()
    expect(field).to_have_attribute("data-activated","yes")
    p.keyboard.press("Escape")
    field.press("Tab")
    assert not field.evaluate("e=>e===document.activeElement")
    print("chat fields",width,field.get_attribute("id"),facts,"click + Tab",flush=True)


@pytest.mark.parametrize("width,lang",[(375,"ru"),(1440,"en")])
def test_chat_controls(tmp_path,width,lang):
    root=tmp_path.resolve()
    with opened(root,tuple(new_id() for _ in range(3)),lang,width) as (p,_):
        p.evaluate("()=>location.hash='chat?new=1'")
        p.evaluate("()=>document.documentElement.style.setProperty('font-size','20px','important')")
        check_access(p,width)
        p.locator("#chat-kind").select_option("agent")
        expect(p.locator('#chat-create [name="agent_id"]')).to_be_visible()
        p.locator("#chat-kind").select_option("model")
        expect(p.locator("#chat-backend")).to_be_visible()
        runs(root,0)
