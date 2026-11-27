"""Product-only model setup and measurement helpers, no direct downloads."""
import os
from support import wait
PROFILE = os.environ.get('SPL_LOCAL_AI_PROFILE', 'qwen3.5-4b')

def prepare(app, profile=PROFILE):
    catalog = app.request('/local-ai/catalog')
    model = next(x for x in catalog['profiles'] if x['id'] == profile)
    if os.environ.get('SPL_GOLDEN_NETWORK')!='1':
        assert model['state'] in {'in_cache','ready'}, 'A verified local cache is required; external model downloads are not authorized in this gate.'
    app.request('/local-ai/models/download', {'profile_id': profile, 'catalog_digest': catalog['digest'], 'consent': True})
    result = wait(lambda: app.request('/local-ai/models/' + profile), lambda x: x['state'] in {'ready', 'failed'}, seconds=3600)
    assert result['state'] == 'ready' and result['hash_verified'], result
    return model

def chat(app, *, session='golden-a', messages=None, tools=None, cache=True, max_tokens=128):
    result = app.request('/local-ai/chat', {'profile_id': PROFILE, 'session_id': session,
        'messages': messages or [{'role': 'system', 'content': 'Answer briefly. /no_think'}, {'role': 'user', 'content': 'Reply hello.'}],
        'tools': tools or [], 'max_tokens': max_tokens, 'cache': cache})
    final = wait(lambda: app.request('/local-ai/generations/' + result['id']), lambda x: x['state'] in {'succeeded', 'failed', 'cancelled', 'unknown'}, seconds=180)
    assert final['state'] == 'succeeded', final
    return final
