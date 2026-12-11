"""Independent build48 findings: canonical clocks and complete small notes."""

from copy import deepcopy
from types import SimpleNamespace
import json
import sys
import pytest
from .test_local_python import python_service as python_service
from .test_agents import approve, publish
from .test_chat_ui2 import js
from spl.personal.recipes.meeting_notes import meeting_notes


def test_active_clock_projects_current_and_historical_turns_without_counting_waits(python_service, monkeypatch):
    s = python_service.service
    clock = [1000.0]
    monkeypatch.setattr(s.agents, "now", lambda: clock[0])
    monkeypatch.setattr(s.agents, "_launch", lambda _: None)
    monkeypatch.setattr(s.local_ai, "model", lambda _: {"state": "ready"})
    a = approve(s, publish(s))
    chat = s.chats.create({"backend": "local", "model": "qwen3.5-4b", "agent_id": a["id"]})
    chat = s.chats.send(chat["id"], {"text": "A first turn."})
    run_id = chat["active"]
    clock[0] = 1002.0
    s.agents._update(run_id, state="running")
    clock[0] = 1020.125
    s.agents._update(run_id, state="waiting_for_answer")
    clock[0] = 1058.25
    s.agents._update(run_id, state="running")
    clock[0] = 1058.5
    s.agents._update(run_id, state="succeeded", end_confirmed=True, answer="Saved answer.")
    for _ in range(2):
        projected = s.chats.get(chat["id"])["messages"][-1]
        canonical = s.agents.status(run_id)
        assert projected["duration_seconds"] == canonical["duration_seconds"] == 18.375
        assert projected["waiting_seconds"] == canonical["waiting_seconds"] == {"queue": 2.0, "answer": 38.125}
        assert "seconds" not in projected["usage"]
    second = s.chats.send(chat["id"], {"text": "A second turn."})
    assert second["messages"][1]["duration_seconds"] == 18.375
    clock[0] += 1
    s.agents._update(second["active"], state="cancelled", end_confirmed=True)
    # A legacy record really has no clock; never use usage.seconds as a guess.
    legacy = s.agents._read(run_id)
    legacy.pop("timing")
    legacy.pop("duration_seconds")
    s.agents._save(legacy)
    assert s.agents.status(run_id)["duration_recorded"] is False
    old = s.chats.get(chat["id"])["messages"][1]
    assert old["duration_seconds"] is None and old["waiting_seconds"] is None
    legacy["duration_seconds"] = 18.375
    s.agents._save(legacy)
    old = s.chats.get(chat["id"])["messages"][1]
    assert old["duration_seconds"] == 18.375 and old["waiting_seconds"] is None
    assert s.agents.status(run_id)["waiting_recorded"] is False


def test_chat_active_time_display_and_near_limit_use_the_same_canonical_value():
    js("""const {agentTurn}=await import(ROOT_URI+'/chat-agent.js');
const m={id:'message',agent_run_id:'run',budgets:{seconds:120,tokens:32768},usage:{seconds:999,tokens:11},duration_seconds:18.125,waiting_seconds:{queue:7.8,answer:38.1}};
let html=agentTurn(m);if(!html.includes('active seconds</dt><dd>18.1 / 120')||html.includes('Turn limit near')||!html.includes('38.1 s waiting'))throw Error('Chat did not use active clock');
m.duration_seconds=102.125;html=agentTurn(m);if(!html.includes('Turn limit near or reached: active seconds'))throw Error('Active near-limit warning missing');
delete m.duration_seconds;html=agentTurn(m);if(!html.includes('Not recorded / 120')||html.includes('Turn limit near'))throw Error('Unknown history invented a clock');
m.duration_seconds=0;html=agentTurn(m);if(!html.includes('0.0 / 120'))throw Error('Recorded zero confused with missing');
m.duration_recorded=false;if(!agentTurn(m).includes('Not recorded / 120'))throw Error('Legacy clock fabricated');""")


@pytest.mark.parametrize("count", [6, 8, 9])
@pytest.mark.parametrize("words", [False, True])
@pytest.mark.parametrize("language", ["en", "ru"])
def test_small_notes_plan_complete_answer_with_reasoning_quotes_and_translations(monkeypatch, count, words, language):
    texts = [
        "Yesterday the workshop reviewed the revised shipping checklist.",
        "Our next review will take place on Thursday at 10:45.",
        "Leila will prepare a detailed recovery guide for the archive team.",
        "We will verify the restored files.",
        "Neither assignment has a deadline yet.",
        "Noah will send the invitation by Wednesday.",
        "After the restore check we will choose the date of the rehearsal.",
        "The team decided to retain an encrypted copy of the archive.",
        "Sofia will document every validation step by next Tuesday.",
    ][:count]
    segments = []
    for i, text in enumerate(texts):
        if words:
            tokens = text.split()
            segments.extend(
                {"start": i * 15 + j / len(tokens) * 10, "end": i * 15 + (j + 1) / len(tokens) * 10, "text": token}
                for j, token in enumerate(tokens)
            )
        else:
            segments.append({"start": i * 15, "end": i * 15 + 10, "text": text})
    transcript = {"language": "en", "segments": segments}
    original = deepcopy(transcript)
    seen = []

    def generate(prompt, **options):
        seen.append((prompt, options))
        assert options["thinking"] == "on" and 2048 <= options["max_tokens"] <= 3584
        ids = [int(line.split()[1]) for line in prompt.splitlines() if line.startswith("Source ")]
        assert ids == list(range(1, count + 1))
        return {
            "unclear_sources": [],
            "facts": [
                {
                    "kind": "action",
                    "text": "Noah will send the invitation by Wednesday."
                    if language == "en"
                    else "Ноа отправит приглашение к среде.",
                    "source": 6,
                    "quote": texts[5],
                    "owner": "Noah",
                    "owner_quote": "Noah",
                    "deadline": "by Wednesday",
                }
            ],
        }

    models = SimpleNamespace(
        chat_info=lambda: {
            "profile_id": "pinned",
            "configuration": {"context_tokens": 4096},
            "max_output_tokens": 8192,
            "max_prompt_bytes": 8192,
        },
        generate=generate,
    )
    monkeypatch.setitem(sys.modules, "splime_task", SimpleNamespace(client=SimpleNamespace(models=models)))
    result = meeting_notes(transcript=transcript, notes_language=language)
    assert len(seen) == 1 and result["transcript"] == original and transcript == original
    assert result["notes_evidence"][0]["deadline"] == "by Wednesday" and result["notes_evidence"][0]["source_id"] == 6
    assert result["notes_evidence"][0]["start"] == 75


def test_longer_quotes_get_more_answer_room_without_increasing_approved_context(monkeypatch):
    calls = []

    def generate(prompt, **options):
        calls.append(options["max_tokens"])
        return {"unclear_sources": [], "facts": []}

    models = SimpleNamespace(
        chat_info=lambda: {"profile_id": "pinned", "configuration": {"context_tokens": 4096}, "max_prompt_bytes": 8192},
        generate=generate,
    )
    monkeypatch.setitem(sys.modules, "splime_task", SimpleNamespace(client=SimpleNamespace(models=models)))
    meeting_notes(
        transcript={
            "language": "en",
            "segments": [
                {
                    "start": i,
                    "end": i + 1,
                    "text": f"Team {i} will verify the detailed archive recovery guide and all validation records before the next rehearsal.",
                }
                for i in range(9)
            ],
        }
    )
    assert len(calls) == 1 and 2048 < calls[0] <= 3584


def test_english_token_copy_and_rerank_accessible_name_match_both_layouts():
    js("""const {tokenLimit}=await import(ROOT_URI+'/token-limits.js');const {rerankResult}=await import(ROOT_URI+'/task-rerank-ui.js');
for(const n of [1,32768]){const html=tokenLimit({limit_reason:{kind:'agent_budget',budget_scope:'chat_turn',total_limit:n,approved_total_limit:32768}});if(!html.includes('Per-turn token budget: '+n+'.')||html.includes('total tokens per turn'))throw Error('Awkward per-turn copy');}
const ranked=rerankResult({input:{documents:['original']},result:{results:[{index:0,score:.8}]}});if(!ranked.includes('aria-label="Ranked documents with excerpts and actions"')||ranked.includes('scroll horizontally')||!ranked.includes('Insert this document into Chat'))throw Error('Rerank label does not describe cards');""")


def test_complex_host_choices_keep_all_warnings_in_one_text_group():
    js("""const {HostCodeChoice}=await import(ROOT_URI+'/host-code.js');const choice=new HostCodeChoice({},{});const html=choice.panel({id:'function',provenance:'generated'});
if((html.match(/class="choice-copy"/g)||[]).length!==2||!html.includes('delete your files, use the network and any credentials')||!html.includes('Container limits enforced by Docker.'))throw Error('Host choice lost grouping or warnings');""")


def test_agent_history_side_list_does_not_invent_zero_for_unknown_legacy_clock():
    js("""const {AgentScreen}=await import(ROOT_URI+'/agents.js');const s=new AgentScreen({},{});
s.runs=[{id:'legacy',kind:'agent',name:'Old run',state:'succeeded',duration_seconds:0,duration_recorded:false}];s.run={id:'legacy'};s.runDetail=()=>'';
let html=s.page('agent-run/legacy');if(!html.includes('class="column-duration">Not recorded</td>'))throw Error('Legacy side-list clock fabricated');
s.runs[0].duration_recorded=true;html=s.page('agent-run/legacy');if(!html.includes('class="column-duration">0 s</td>'))throw Error('Recorded zero lost');s.retire();""")


def timing_result(monkeypatch, quote, text, *, kind="action", deadline="", owner=""):
    generated = {
        "kind": kind,
        "text": text,
        "source": 1,
        "quote": quote,
        "owner": owner,
        "owner_quote": owner,
        "deadline": deadline,
    }
    seen = []

    def generate(prompt, **options):
        seen.append(options)
        return {"unclear_sources": [], "facts": [generated]}

    models = SimpleNamespace(
        chat_info=lambda: {"profile_id": "pinned", "configuration": {"context_tokens": 4096}, "max_prompt_bytes": 8192},
        generate=generate,
    )
    monkeypatch.setitem(sys.modules, "splime_task", SimpleNamespace(client=SimpleNamespace(models=models)))
    result = meeting_notes(
        transcript={"language": "en", "segments": [{"start": 0, "end": 3, "text": quote}]}, notes_language="ru"
    )
    assert len(seen) == 1 and result["notes_evidence"][0]["quote"] == quote
    assert result["notes_evidence"][0]["deadline"] == deadline and result["notes_evidence"][0]["owner"] == owner
    assert generated["text"] == text and generated["deadline"] == deadline
    return result


@pytest.mark.parametrize(
    "day,by,on,before",
    [
        ("Monday", "к понедельнику", "в понедельник", "до понедельника"),
        ("Tuesday", "ко вторнику", "во вторник", "до вторника"),
        ("Wednesday", "к среде", "в среду", "до среды"),
        ("Thursday", "к четвергу", "в четверг", "до четверга"),
        ("Friday", "к пятнице", "в пятницу", "до пятницы"),
        ("Saturday", "к субботе", "в субботу", "до субботы"),
        ("Sunday", "к воскресенью", "в воскресенье", "до воскресенья"),
    ],
)
def test_source_bound_weekdays_have_correct_russian_cases_and_verbatim_evidence(monkeypatch, day, by, on, before):
    result = timing_result(
        monkeypatch,
        "Noah will send the invitation by " + day + ".",
        "Ноа отправит приглашение к " + day + ".",
        deadline="by " + day,
        owner="Noah",
    )
    assert result["notes_evidence"][0]["text"] == "Ноа отправит приглашение " + by + "."
    for english, russian, expected in [
        ("on", "в", on),
        ("before", "до", before),
        ("after", "после", before.replace("до ", "после ")),
    ]:
        quote = "The team will meet " + english + " " + day + "."
        text = "Команда встретится " + russian + " " + day + "."
        result = timing_result(monkeypatch, quote, text, kind="event")
        assert result["notes"]["summary"] == "Команда встретится " + expected + "."
        assert result["notes_evidence"][0]["deadline"] == ""


def test_weekday_formatter_preserves_people_named_after_days_and_marked_quotes(monkeypatch):
    result = timing_result(
        monkeypatch,
        "Wednesday will send the invitation by Friday.",
        "Wednesday отправит приглашение к Friday.",
        deadline="by Friday",
        owner="Wednesday",
    )
    assert result["notes_evidence"][0]["text"] == "Wednesday отправит приглашение к пятнице."
    result = timing_result(monkeypatch, "Wednesday completed the report.", "Wednesday завершил отчёт.", kind="event")
    assert result["notes"]["summary"] == "Wednesday завершил отчёт."
    result = timing_result(
        monkeypatch, "The team will meet on Wednesday.", "Команда встретится в «Wednesday».", kind="event"
    )
    assert result["notes"]["summary"] == "Команда встретится в «Wednesday»."
    result = timing_result(
        monkeypatch,
        "The team will review Wednesday.com on Wednesday.",
        "Команда проверит данные на Wednesday.com в Wednesday.",
        kind="event",
    )
    assert result["notes"]["summary"] == "Команда проверит данные на Wednesday.com в среду."


def test_relative_timing_is_translated_without_inventing_a_date_or_an_action_deadline(monkeypatch):
    result = timing_result(
        monkeypatch,
        "Noah will send the invitation by next Tuesday.",
        "Ноа отправит приглашение к next Tuesday.",
        deadline="by next Tuesday",
        owner="Noah",
    )
    assert result["notes_evidence"][0]["text"] == "Ноа отправит приглашение к следующему вторнику."
    result = timing_result(
        monkeypatch,
        "The team will meet after this Wednesday.",
        "Команда встретится после this Wednesday.",
        kind="event",
    )
    assert result["notes"]["summary"] == "Команда встретится после этой среды."
    assert result["notes_evidence"][0]["deadline"] == ""


def test_official_recipe_passes_the_existing_source_review_front_door():
    from spl.personal.recipes import CATALOG, manifest
    from spl.personal.source_signature import inspect_source

    recipe = manifest(next(r for r in CATALOG if r["id"] == "meeting-notes"))
    inspected = inspect_source({"text": recipe["source"], "entrypoint": None})
    assert inspected["selected"] == "meeting_notes"
    selected = next(f for f in inspected["functions"] if f["name"] == "meeting_notes")
    assert selected["supported"] and selected["input_schema"]["properties"]["transcript"]
    assert recipe["model_access"]["max_calls"] == 64 and recipe["model_access"]["max_tokens"] == 262144


def test_shared_wait_labels_distinguish_recorded_zero_and_missing_legacy_clocks():
    js("""const {waitTimes}=await import(ROOT_URI+'/agent-trace.js');
if(waitTimes({waiting_seconds:{queue:0,answer:0},waiting_recorded:false})!=='Waiting: Not recorded.')throw Error('Legacy waiting clock fabricated');
if(!waitTimes({waiting_seconds:{queue:0,answer:0},waiting_recorded:true}).includes('0.0 s in queue · 0.0 s waiting'))throw Error('Recorded zero lost');
if(!waitTimes({waiting_seconds:{queue:7.8,answer:38.1}}).includes('7.8 s in queue · 38.1 s waiting'))throw Error('Canonical waits changed');""")
