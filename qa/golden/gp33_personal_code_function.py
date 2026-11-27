#!/usr/bin/env python3
"""A4/A7: actual Function revisions and independently valid launcher codes."""
import re,subprocess,sys
from support import Personal,main,operation,APIError

def check():
    with Personal() as app:
        first=app.approve(app.solution('def get_note() -> str:\n    return "Meeting at 10"\n'))
        assert first['side_effects'] is True
        changed=app.request('/functions/'+first['id']+'/versions',{'operation_id':operation(),
            'source':first['source'],'filename':first['filename'],'entrypoint':first['entrypoint'],
            'name':first['name'],'dependencies':[],'provenance':'owner','side_effects':False})
        assert changed['state']=='draft' and changed['version']==first['version']+1 and changed['side_effects'] is False
        try:app.request('/python/solutions/'+changed['id']+'/approve',{'operation_id':operation(),'source_digest':first['source_digest']})
        except APIError as exc:assert exc.status==409
        else:raise AssertionError('An old approval authorized changed side effects')
        assert app.approve(changed)['state']=='approved'
        def code():
            output=subprocess.check_output([sys.executable,'-m','spl.personal.launcher','--home',str(app.home),'code'],env=app.env,text=True,timeout=5)
            return re.findall(r'\b[0-9]{8}\b',output)[-1]
        older,newer=code(),code();assert older!=newer
        body=lambda value:{'code':value,'installation_id':app.session['installation_id'],'generation':app.headers['X-SPL-Generation']}
        app.request('/bootstrap/exchange',body(older));app.request('/bootstrap/exchange',body(newer))
        try:app.request('/bootstrap/exchange',body(older))
        except APIError as exc:assert exc.status==401
        else:raise AssertionError('A used code was accepted twice')
if __name__=='__main__':main(33,check)
