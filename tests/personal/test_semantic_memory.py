"""Pure semantic plans, complete-result validation and stable source memory."""
from copy import deepcopy
import json
import math
from pathlib import Path

import pytest

from spl.personal import context_memory as exact
from spl.personal import semantic_memory as semantic


SCOPE = 'chat:synthetic-semantic'
MODEL = {'profile': 'selected-model', 'revision': 'pinned-runtime'}


def count(rows):
    return math.ceil(len(json.dumps(rows, ensure_ascii=False).encode())/4)


def setup(turns=4, size=240):
    rows = [{'role': 'system', 'content': 'Exact instructions remain authoritative.'}]
    for index in range(turns):
        rows += [{'role': 'user', 'content': f'Selected phase{index}: VALUE-{index}-ZX. Keep original files. '+ 'Background record '*size},
            {'role': 'assistant', 'content': f'Observed phase {index}; its tool result is unconfirmed.'}]
    rows += [{'role': 'user', 'content': 'Continue the saved analysis; which phases were agreed?'}]
    fallback = exact.plan(rows, count=count, input_limit=2400, scope=SCOPE, memory_tokens=512)
    assert fallback['memory'] and fallback['fits']
    return rows, fallback


def prepare(rows, fallback, **changes):
    return semantic.prepare(rows, fallback, count=count, input_limit=16000,
        model_identity=MODEL, scope=SCOPE, output_limit=256, **changes)


def response(request, **changes):
    return {'goal': 'Continue the user analysis while preserving original files.',
        'decisions': ['Retain the user choices; do not replace them with unconfirmed assistant claims.'],
        'progress': ['Only the recorded discussion is known; no new execution occurred.'],
        'open_items': ['The analysis remains unfinished.'], 'corrections': [],
        'source_messages': request['source_message_ids'], 'complete': True, **changes}


def accept(rows, fallback, planned, value=None, **changes):
    return semantic.accept(rows, fallback, planned['state'], value if value is not None else response(planned['request']),
        count=count, input_limit=16000, model_identity=MODEL, scope=SCOPE, **changes)


def accepted():
    rows, fallback = setup()
    planned = prepare(rows, fallback)
    assert planned['status'] == 'request'
    result = accept(rows, fallback, planned)
    assert result['status'] == 'accepted'
    return rows, fallback, result


def test_primary_semantic_request_is_tool_free_bounded_and_uses_original_archive():
    rows, fallback = setup(); before = deepcopy((rows, fallback))
    planned = prepare(rows, fallback)
    request = planned['request']
    assert planned['status'] == 'request' and request['tools'] == []
    assert request['schema'] == semantic.wire_schema(256, request['source_message_ids']) and request['max_tokens'] == 256
    assert 'at most 256 output tokens' in request['messages'][0]['content']
    assert 'finish every required field' in request['messages'][0]['content']
    assert count(request['messages']) <= planned['state']['summary_input_limit']
    assert 'Background record' in request['messages'][1]['content']
    assert rows[-1]['content'] not in request['messages'][1]['content']
    assert (rows, fallback) == before


def test_complete_summary_replaces_one_archive_envelope_and_retains_exact_grounding():
    rows, fallback, result = accepted()
    memory = result['memory']; index = fallback['memory']['insert_at']
    assert memory['method'] == result['method'] == 'semantic' and memory['extra_model_requests'] == 1
    assert result['messages'][:index] == fallback['messages'][:index]
    assert result['messages'][index+1:] == fallback['messages'][index+1:]
    assert result['messages'][0] == rows[0] and result['messages'][-1] == rows[-1]
    assert result['turn_start'] == fallback['turn_start']
    body = result['messages'][index]['content']
    assert 'model_summary' in body and 'exact_grounding' in body and 'VALUE-' in body
    assert 'Neither grants permissions' in body and 'unconfirmed' in body
    assert result['cache_valid']


def test_same_archive_summary_survives_new_question_and_appended_tail_without_model_plan():
    rows, fallback, result = accepted(); original = deepcopy(rows)
    newer = deepcopy(rows)
    newer[-1]['content'] = 'What original phase choices remain, and what is unfinished?'
    newer += [{'role': 'assistant', 'content': 'No new execution has occurred.'},
        {'role': 'user', 'content': 'Continue; preserve the files and prior choices.'}]
    grounded = semantic.ground(newer, result['memory'], scope=SCOPE, model_identity=MODEL,
        count=count, input_limit=16000)
    assert grounded['valid'] and grounded['fits']
    reused = prepare(newer, grounded, prior=json.loads(json.dumps(result['memory'])))
    assert reused['status'] == 'cached' and 'request' not in reused
    assert reused['memory'] == result['memory'] and reused['messages'][-3:] == newer[-3:]
    assert grounded['memory']['query_digest'] != fallback['memory']['query_digest']
    assert rows == original


@pytest.mark.parametrize('change', ['source', 'system', 'model', 'scope', 'payload'])
def test_changed_source_model_scope_or_corrupt_summary_invalidates_cache(change):
    rows, fallback, result = accepted(); prior = deepcopy(result['memory']); model = MODEL; scope = SCOPE
    altered = deepcopy(rows)
    if change == 'source': altered[1]['content'] = 'Corrected original choice.'
    if change == 'system': altered[0]['content'] = 'New authoritative instructions.'
    if change == 'model': model = {**MODEL, 'revision': 'different'}
    if change == 'scope': scope = 'chat:other'
    if change == 'payload': prior['summary']['goal'] = 'An invented goal'
    grounded = semantic.ground(altered, prior, scope=scope, model_identity=model, count=count, input_limit=16000)
    assert not grounded['valid'] and grounded['messages'] == altered


@pytest.mark.parametrize('finish', ['length', 'cancelled', 'error', 'unknown', None])
def test_complete_looking_json_from_incomplete_generation_is_rejected(finish):
    rows, fallback = setup(); planned = prepare(rows, fallback); before = deepcopy(fallback)
    result = accept(rows, fallback, planned, finish_reason=finish)
    assert result['status'] == 'fallback' and result['messages'] == fallback['messages']
    assert result['memory'] is None and fallback == before


@pytest.mark.parametrize('changes', [{'tool_calls': [{'id': 'one'}]}, {'refusal': True}])
def test_tool_attempt_or_refusal_cannot_become_archive_memory(changes):
    rows, fallback = setup(); planned = prepare(rows, fallback)
    assert accept(rows, fallback, planned, **changes)['status'] == 'fallback'


@pytest.mark.parametrize('value', ['{', '{} trailing', '{}', 'I cannot comply.',
    '{"goal":"a","goal":"b"}', '{"goal":NaN}'])
def test_malformed_refusal_duplicate_and_nonfinite_json_are_rejected(value):
    rows, fallback = setup(); planned = prepare(rows, fallback)
    result = accept(rows, fallback, planned, value)
    assert result['status'] == 'fallback' and result['messages'] == fallback['messages']


@pytest.mark.parametrize('changes', [{'complete': False}, {'source_messages': [999999]}, {'source_messages': [True]},
    {'goal': ''}, {'goal': 'x'*1025}, {'progress': ['x'*769]}, {'open_items': [None]}, {'extra': 'not allowed'}])
def test_incomplete_oversized_or_foreign_citation_object_is_rejected(changes):
    rows, fallback = setup(); planned = prepare(rows, fallback)
    result = accept(rows, fallback, planned, response(planned['request'], **changes))
    assert result['status'] == 'fallback'


def test_complete_whole_json_fence_is_parsed_without_repair_or_execution():
    rows, fallback = setup(); planned = prepare(rows, fallback)
    text = '```json\n'+json.dumps(response(planned['request']))+'\n```'
    assert accept(rows, fallback, planned, text)['status'] == 'accepted'


def test_valid_response_that_does_not_fit_is_rejected_whole_not_cut():
    rows, fallback = setup(); planned = prepare(rows, fallback)
    value = response(planned['request'], progress=['Complete recorded sentence. '*25]*10)
    assert len(json.dumps(value).encode()) < semantic.MAX_SUMMARY_BYTES
    result = semantic.accept(rows, fallback, planned['state'], value, count=count,
        input_limit=1000, model_identity=MODEL, scope=SCOPE)
    assert result['status'] == 'fallback' and result['messages'] == fallback['messages']
    assert value['progress'][0].endswith('sentence. ')


def test_state_and_saved_history_changes_cannot_accept_a_delayed_summary():
    rows, fallback = setup(); planned = prepare(rows, fallback)
    planned['state']['output_limit'] += 1
    assert accept(rows, fallback, planned)['status'] == 'fallback'
    planned = prepare(rows, fallback); rows[1]['content'] += ' A new correction.'
    assert accept(rows, fallback, planned)['status'] == 'fallback'


def test_bounded_map_merge_reports_omitted_middle_and_never_exceeds_three_calls():
    rows, fallback = setup(turns=30, size=250)
    planned = prepare(rows, fallback, summary_input_limit=2400)
    assert planned['status'] == 'request' and len(planned['state']['chunks']) == 2
    assert planned['request']['coverage']['messages_not_sent'] > 0
    calls = 0
    while planned['status'] == 'request':
        assert count(planned['request']['messages']) <= 2400 and planned['request']['tools'] == []
        planned = accept(rows, fallback, planned); calls += 1
        assert calls <= 3
    assert planned['status'] == 'accepted' and calls == 3
    assert planned['memory']['coverage']['complete_archive_supplied'] is False
    assert planned['memory']['extra_model_requests'] == 3


def test_huge_single_archived_message_has_explicit_partial_view_not_silent_cut():
    rows, fallback = setup()
    rows[1]['content'] = 'Explicit identifier: A9-XD. '+ 'huge original data '*20000
    fallback = exact.plan(rows, count=count, input_limit=2400, scope=SCOPE, memory_tokens=512)
    planned = prepare(rows, fallback)
    assert planned['status'] == 'request'
    assert planned['request']['coverage']['bounded_source_text'] is True
    unit = next(unit for unit in planned['state']['chunks'][0] if unit['message'] == 1)
    assert unit['complete_text'] is False and 'A9-XD' in unit['text']
    assert 'full' in unit['omission'].casefold() or 'complete' in unit['omission'].casefold()


def test_grounding_does_not_compact_original_agent_user_or_open_tool_pairs():
    rows = [{'role': 'system', 'content': 'Agent rules'}, {'role': 'user', 'content': 'Original current task'}]
    for index in range(5):
        rows += [{'role': 'assistant', 'content': None, 'tool_calls': [{'id': str(index), 'function': {'name': 'inspect', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': str(index), 'content': 'Recorded data '*500}]
    rows += [{'role': 'user', 'content': 'Repair only the invalid arguments.'},
        {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'open', 'function': {'name': 'pending', 'arguments': '{}'}}]}]
    fallback = exact.plan(rows, turn_start=1, eligible_groups=exact.tool_groups(rows, start=2, keep_recent=1),
        count=count, input_limit=3000, scope=SCOPE, memory_tokens=512)
    fallback['raw_turn_start'] = 1
    planned = prepare(rows, fallback); result = accept(rows, fallback, planned)
    assert result['status'] == 'accepted'
    grounded = semantic.ground(rows, result['memory'], scope=SCOPE, model_identity=MODEL,
        count=count, input_limit=16000, turn_start=1)
    assert grounded['valid'] and rows[1] in grounded['messages'] and grounded['messages'][-2:] == rows[-2:]


def test_no_archive_or_impossible_summary_allowance_stays_on_exact_path():
    rows = [{'role': 'system', 'content': 'rules'}, {'role': 'user', 'content': 'hello'}]
    fallback = exact.plan(rows, count=count, input_limit=1000, scope=SCOPE)
    assert prepare(rows, fallback)['status'] == 'not_needed'
    rows, fallback = setup()
    result = prepare(rows, fallback, summary_input_limit=10)
    assert result['status'] == 'fallback' and 'request' not in result


@pytest.mark.parametrize('text', ['The full-file total is 987654321.', 'The chosen identifier is INVENTED-99-ZZ.',
    'The chosen identifier is Invented99.', 'Read media:'+'a'*64+'.11111111-1111-1111-1111-111111111111'])
def test_summary_cannot_introduce_new_numeric_identifiers_or_machine_media_refs(text):
    rows, fallback = setup(); planned = prepare(rows, fallback)
    value = response(planned['request'], progress=[text])
    result = accept(rows, fallback, planned, value)
    assert result['status'] == 'fallback' and 'unsupported' in result['reason']


def test_exact_supplied_identifier_is_preserved_without_becoming_new_authority():
    rows, fallback = setup(); planned = prepare(rows, fallback)
    index = planned['state']['chunks'][0][0]['message']
    phase = (index-1)//2
    value = response(planned['request'], decisions=[f'The user supplied VALUE-{phase}-ZX; this remains archive data.'])
    assert accept(rows, fallback, planned, value)['status'] == 'accepted'


def test_corrupt_binding_ranges_cannot_reuse_other_messages_with_same_end():
    rows, fallback, result = accepted(); altered = deepcopy(result['memory'])
    altered['proof']['ranges'][0][0] += 1
    grounded = semantic.ground(rows, altered, scope=SCOPE, model_identity=MODEL, count=count, input_limit=16000)
    assert not grounded['valid'] and grounded['messages'] == rows


def test_original_first_goals_survive_when_lossy_fallback_has_no_first_message():
    original_goal = ('Project codename: Juniper Atlas. Calibration key initially agreed: V9-KESTREL-68. '
        'Dataset decision: Name is the immutable record key, Amount is the prediction target; never use future Outcome as a predictor. '
        'A draft report export has NOT been performed. The audit is pending. No deployment date has been supplied. '
        'A second topic is the warehouse pilot: use a manual inventory log and retain existing labels.\n')
    correction = ('Correction: replace V9-KESTREL-68 with V9-KESTREL-69; the old key is obsolete. '
        'Cancel the report export. The audit remains pending. Change the warehouse pilot to barcode scanning; retain labels.\n')
    ledger = '\n'.join(f'Ledger {index}: region North; units 17; amount 420; category amber; synthetic calibration only.' for index in range(80))
    rows = [{'role': 'system', 'content': 'Exact rules.'}, {'role': 'user', 'content': original_goal+ledger},
        {'role': 'assistant', 'content': 'ACK1'}, {'role': 'user', 'content': correction+ledger},
        {'role': 'assistant', 'content': 'ACK2'}, {'role': 'user', 'content': 'Read only the visible file schema.'},
        {'role': 'assistant', 'content': 'Visible schema is Name, Amount, Group; full totals are unknown.'},
        {'role': 'user', 'content': 'Repeat agreed facts; do not invent missing evidence.'},
        {'role': 'assistant', 'content': 'Some facts were not found in the prior supplied view.'},
        {'role': 'user', 'content': 'Which calibration key remains current and is the audit complete?'},
        {'role': 'assistant', 'content': 'The audit remains pending.'},
        {'role': 'user', 'content': 'Review original statements and corrections.'}]
    memory = exact._checkpoint(rows, [(1, 11)], SCOPE, 8000, {'correction', 'audit'}, 11)
    memory['evidence']['excerpts'] = [item for item in memory['evidence']['excerpts'] if item['message'] != 1]
    memory['evidence_digest'] = exact._digest(memory['evidence'])
    restored = exact.restore(rows, memory, scope=SCOPE, turn_start=11)
    assert restored['valid'] and not any(item['message'] == 1 for item in memory['evidence']['excerpts'])
    fallback = {**restored, 'memory': memory, 'compressed_groups': 5, 'input_tokens': count(restored['messages'])}
    planned = semantic.prepare(rows, fallback, count=count, input_limit=8000, summary_input_limit=2400,
        model_identity=MODEL, scope=SCOPE, output_limit=256)
    assert planned['status'] == 'request'
    source_units = [unit for chunk in planned['state']['chunks'] for unit in chunk]
    first = next(unit for unit in source_units if unit['message'] == 1)
    assert all(value in first['text'] for value in ('Juniper Atlas', 'Name is the immutable record key', 'warehouse pilot'))
    assert all(unit['text'] for unit in source_units)
    assert {unit['message'] for unit in source_units} == set(range(1, 11))
    assert 'exact_grounding' not in json.loads(planned['request']['messages'][1]['content'])
    assert count(planned['request']['messages']) <= 2400


def test_source_policy_invalidates_old_semantic_checkpoint_even_with_unchanged_archive():
    rows, fallback, result = accepted(); original = deepcopy(rows)
    prior = deepcopy(result['memory']); prior['version'] = 1
    assert not semantic.ground(rows, prior, count=count, input_limit=16000,
        model_identity=MODEL, scope=SCOPE)['valid']
    planned = prepare(rows, fallback, prior=prior)
    assert planned['status'] == 'request' and planned['state']['version'] == 2
    assert planned['request']['coverage']['source_policy'] == 'original_text_fair_views_v2'
    assert rows == original


def test_fair_source_views_are_exact_original_spans_and_never_empty_substitutes():
    rows, fallback = setup(turns=10, size=600)
    # A query-ranked fallback can discard any source. The source planner is
    # intentionally independent of which old snippets happen to survive.
    fallback['memory']['evidence']['excerpts'] = []
    fallback['memory']['evidence']['omitted_messages'] = fallback['memory']['evidence']['compressed_messages']
    fallback['memory']['evidence_digest'] = exact._digest(fallback['memory']['evidence'])
    fallback['messages'] = exact.restore(rows, fallback['memory'], scope=SCOPE)['messages']
    planned = prepare(rows, fallback, summary_input_limit=2800)
    assert planned['status'] == 'request'
    saw_partial = False
    for chunk in planned['state']['chunks']:
        for unit in chunk:
            original = exact._text(rows[unit['message']])
            assert unit['text'] and unit['original_text_chars'] == len(original)
            assert unit['text'] == '\n'.join(original[begin:end] for begin, end in unit['source_spans'])
            if unit['complete_text']:
                assert unit['text'] == original
            else:
                saw_partial = True
                assert 'original' in unit['omission'] and sum(end-begin for begin, end in unit['source_spans']) < len(original)
    assert saw_partial and not planned['request']['coverage']['complete_archive_supplied']
    assert planned['request']['coverage']['bounded_message_ids']


def test_full_original_text_is_preferred_when_it_fits_without_the_final_sidecar():
    rows, fallback = setup()
    planned = prepare(rows, fallback)
    assert len(planned['state']['chunks']) == 1
    assert planned['request']['coverage']['complete_archive_supplied'] is True
    assert all(unit['complete_text'] and unit['text'] == exact._text(rows[unit['message']])
        for unit in planned['state']['chunks'][0])
    assert planned['state'].get('grounding') is None
    assert 'exact_grounding' not in json.loads(planned['request']['messages'][1]['content'])


def test_claims_cannot_be_laundered_from_unsent_final_exact_grounding():
    rows, fallback = setup()
    fabricated = 'PRESERVED-EXACT-987654321'
    fallback['memory']['evidence']['references'].append({'field': 'filename', 'value': fabricated, 'message': 1, 'role': 'user'})
    fallback['memory']['evidence_digest'] = exact._digest(fallback['memory']['evidence'])
    fallback['messages'] = exact.restore(rows, fallback['memory'], scope=SCOPE)['messages']
    planned = prepare(rows, fallback)
    assert fabricated not in planned['request']['messages'][1]['content']
    result = accept(rows, fallback, planned, response(planned['request'], decisions=[fabricated]))
    assert result['status'] == 'fallback' and 'unsupported' in result['reason']


def dev44_replay():
    fixture = json.loads((Path(__file__).parent/'fixtures'/'semantic_memory_dev44.json').read_text())
    rows = [{'role': 'system', 'content': 'Preserve original user decisions and their corrections.'},
        *fixture['original_messages'], {'role': 'user', 'content': 'Continue without inventing missing evidence.'}]
    memory = exact._checkpoint(rows, [(1, 11)], SCOPE, 6000, {'goal', 'audit'}, 11)
    restored = exact.restore(rows, memory, scope=SCOPE, turn_start=11)
    fallback = {**restored, 'memory': memory, 'compressed_groups': 5, 'input_tokens': count(restored['messages'])}
    planned = prepare(rows, fallback)
    assert planned['status'] == 'request'
    return rows, fallback, planned, fixture['response']


def test_genuine_dev44_cited_item_response_accepts_whole_and_stores_canonical_strings():
    rows, fallback, planned, value = dev44_replay(); original = deepcopy(value)
    result = accept(rows, fallback, planned, json.dumps(value))
    assert result['status'] == 'accepted', result['reason']
    canonical = result['memory']['summary']
    assert canonical['source_messages'] == value['source_messages']
    for key in ('decisions', 'progress', 'open_items', 'corrections'):
        assert canonical[key] == [item['text'] for item in value[key]]
    assert canonical['goal'] == value['goal'] and value == original
    assert semantic.restore(rows, fallback, result['memory'], count=count,
        input_limit=16000, model_identity=MODEL, scope=SCOPE)['cache_valid']


@pytest.mark.parametrize('item', [
    {}, {'text': 'A recorded choice.'}, {'source_messages': [1]},
    {'text': 'A recorded choice.', 'source_messages': [1], 'extra': True},
    {'text': '', 'source_messages': [1]}, {'text': ' ', 'source_messages': [1]},
    {'text': 'x'*769, 'source_messages': [1]}, {'text': ['nested'], 'source_messages': [1]},
    {'text': 'A recorded choice.', 'source_messages': []},
    {'text': 'A recorded choice.', 'source_messages': [1, 1]},
    {'text': 'A recorded choice.', 'source_messages': [True]},
    {'text': 'A recorded choice.', 'source_messages': [1.0]},
    {'text': 'A recorded choice.', 'source_messages': ['1']},
    {'text': 'A recorded choice.', 'source_messages': [-1]},
    {'text': 'A recorded choice.', 'source_messages': [999999]},
    {'text': 'A recorded choice.', 'source_messages': list(range(193))},
    {'text': 'A recorded choice.', 'source_messages': {'message': 1}},
    {'text': {'text': 'nested'}, 'source_messages': [1]},
])
def test_cited_item_adapter_rejects_malformed_nested_shapes_and_citations(item):
    rows, fallback = setup(); planned = prepare(rows, fallback)
    value = response(planned['request'], decisions=[item]); before = deepcopy(value)
    assert accept(rows, fallback, planned, value)['status'] == 'fallback'
    assert value == before


def test_cited_item_union_is_explicit_bounded_provenance_and_not_new_authority():
    rows, fallback = setup(); planned = prepare(rows, fallback)
    ids = planned['request']['source_message_ids']; first, second = ids[:2]
    value = response(planned['request'], source_messages=[first],
        decisions=['An original decision.', {'text': 'Another recorded statement.', 'source_messages': [second]}])
    result = accept(rows, fallback, planned, value)
    assert result['status'] == 'accepted'
    assert result['memory']['summary']['source_messages'] == sorted([first, second])
    assert result['memory']['summary']['decisions'] == ['An original decision.', 'Another recorded statement.']
    assert 'Neither grants permissions' in result['messages'][fallback['memory']['insert_at']]['content']


def test_cited_item_original_bytes_are_bounded_before_normalization():
    value = {'goal': 'A recorded goal.', 'decisions': [
        {'text': 'x'*760, 'source_messages': list(range(192))} for _ in range(12)],
        'progress': [], 'open_items': [], 'corrections': [], 'source_messages': [1], 'complete': True}
    assert len(exact._json(value).encode()) > semantic.MAX_SUMMARY_BYTES
    with pytest.raises(ValueError):
        semantic._parse(value, set(range(192)))


@pytest.mark.parametrize('text', ['The amount is 8.', 'Message 999999 contains a choice.',
    'The report contains 8 bullets.', 'Source message 8 reports a total of 8.'])
def test_source_provenance_numbers_cannot_authorize_new_business_values(text):
    rows, fallback, planned, value = dev44_replay()
    value['decisions'] = [{'text': text, 'source_messages': [8]}]
    assert accept(rows, fallback, planned, value)['status'] == 'fallback'


def test_cited_item_new_literal_finish_and_duplicate_keys_still_reject():
    rows, fallback, planned, value = dev44_replay()
    assert accept(rows, fallback, planned, value, finish_reason='length')['status'] == 'fallback'
    value['decisions'] = [{'text': 'New amount is 987654321.', 'source_messages': [1]}]
    assert accept(rows, fallback, planned, value)['status'] == 'fallback'
    payload = json.dumps(response(planned['request'], decisions=[{'text': 'Original', 'source_messages': [1]}]))
    payload = payload.replace('"text": "Original"', '"text": "Original", "text": "Replacement"')
    assert accept(rows, fallback, planned, payload)['status'] == 'fallback'


@pytest.mark.parametrize('limit,items', [(32, 1), (64, 1), (128, 1), (256, 1), (512, 2), (768, 2), (1536, 3), (4096, 3)])
def test_wire_schema_is_dynamic_compact_and_accepted_by_actual_native_adapter(limit, items):
    from spl.personal.inference_adapter import output_schema
    ids = list(range(1, 193))
    schema = semantic.wire_schema(limit, ids)
    assert output_schema(schema) == schema
    properties = schema['properties']
    assert schema['additionalProperties'] is False and set(schema['required']) == semantic._FIELDS
    assert properties['complete'] == {'type': 'boolean', 'enum': [True]}
    assert properties['source_messages']['items']['enum'] == ids
    assert properties['source_messages']['minItems'] == 1
    assert properties['source_messages']['maxItems'] == 12
    assert 1 <= properties['goal']['minLength'] <= properties['goal']['maxLength'] <= 256
    for key in ('decisions', 'progress', 'open_items', 'corrections'):
        assert properties[key]['minItems'] == 0 and properties[key]['maxItems'] == items
        assert properties[key]['items']['type'] == 'string'
        assert 1 <= properties[key]['items']['minLength'] <= properties[key]['items']['maxLength'] <= 192
    assert 'const' not in exact._json(schema) and 'uniqueItems' not in exact._json(schema)


@pytest.mark.parametrize('limit,ids', [(0, [1]), (True, [1]), (4097, [1]), (256, []),
    (256, [1, 1]), (256, [True]), (256, [-1]), (256, list(range(193)))])
def test_wire_schema_rejects_invalid_or_unbounded_inputs(limit, ids):
    with pytest.raises(ValueError):
        semantic.wire_schema(limit, ids)


def test_summary_prompt_and_request_share_exact_compact_wire_schema():
    rows, fallback = setup(); planned = prepare(rows, fallback)
    request = planned['request']; instructions = request['messages'][0]['content']
    assert exact._json(request['schema']) in instructions
    assert 'about 128 output tokens' in instructions and 'One short sentence per item' in instructions
    assert 'Empty sections stay empty' in instructions
    assert 'current durable state' in instructions and 'superseded' in instructions
    assert 'catalogue' in instructions and 'Collapse duplicate' in instructions
    assert semantic.SCHEMA['properties']['decisions']['maxItems'] == 12


def test_genuine_dev45_repetitive_truncated_response_still_rejects_without_cutting():
    fixture = json.loads((Path(__file__).parent/'fixtures'/'semantic_memory_dev45.json').read_text())
    rows, fallback, planned, _ = dev44_replay()
    assert fixture['finish_reason'] == 'length' and fixture['output_tokens'] == 768
    assert fixture['text'].count('Assistant incorrectly claimed') > 12
    original = deepcopy(fixture)
    result = accept(rows, fallback, planned, fixture['text'], finish_reason=fixture['finish_reason'])
    assert result['status'] == 'fallback' and result['messages'] == fallback['messages']
    assert result['memory'] is None and fixture == original
