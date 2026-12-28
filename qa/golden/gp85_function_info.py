"""Round trip through the installed Personal API."""
import os
from support import Personal, operation, main, APIError


def check():
    os.environ['SPL_FUNCTION_INFO']='1'
    with Personal() as app:
        app.setup()
        f=app.approve(app.solution('def f1(days: int) -> bool:\n    """Late shipments"""\n    return days>3'))
        path='/functions/'+f['id']
        original=app.request(path+'/export')
        card=app.request(path+'/info')
        assert card['revision']==0 and card['suggestion']['origin']=='declared'
        req=dict(operation_id=operation(),format=card['format'],function_ref=f['function_ref'],
                 expected_revision=0,action='approve',body=card['suggestion']['body'])
        result=app.request(path+'/info',req)
        assert app.request(path+'/info',req)==result
        try:app.request(path+'/info',dict(req,operation_id=operation()))
        except APIError as exc:assert exc.status==409
        else:raise AssertionError('stale revision')
        assert original==app.request(path+'/export')
        assert app.finish(app.run(f,{'days':5}))['result'] is True


if __name__=='__main__':main(85,check)
