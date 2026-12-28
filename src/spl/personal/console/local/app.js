import {ui as interfaceText} from './ui-copy.js';
import * as fleetModelAccess from './fleet-access.js';
import {Network} from './network.js';
import {LanguageSettings} from './language-settings.js';
import {ui} from './ui-copy.js';
import {ProcessAutomation} from './process-automation.js';
import {conversationPanel,workspaceURL} from './chat-workspace.js';
import {ProcessScreen} from './processes.js';
import {SpeechDefaults} from './speech-defaults.js';
import {PrivacyUsageScreen} from './privacy-usage.js';
import {HubScreen} from './hub.js';
import {syncFilePickers} from './file-picker.js';
import {syncControlGeometry} from './geometry.js';
import {PopupController} from './popups.js';
import {HostCodeChoice} from './host-code.js';
import {TaskWorkspace} from './task-workspace.js';
import {CommandPalette} from './command-palette.js';
import {ownerDialog} from './dialog.js';
import {activityTab,acknowledgeTab} from './chat-activity.js';
import {ChatScreen} from './chat.js';
import {ExperienceScreen} from './experience.js';
import {SandboxSettingsScreen} from './sandbox.js';
import {patchContent} from '../ui/patchContent.js';
import {ApprovedToolsScreen} from './approved-tools.js';
import {NativeModelScreen} from './native-models.js';
import {AgentScreen} from './agents.js';
import {PythonScreen} from './python.js';
import {masterDetail,setupView,capabilitiesView} from './density.js';
import {parseNumbers,decimalText} from './inputs.js';
import { resourceDisplay, resourceQuantity, resourcesView, generalView, aboutView, mediaStorageView, reducesLimitsBelowUse } from './presentation.js';
import { HomeWorkspace, attentionStates, taskRows } from './workspace.js';
import {HomeActions} from './home-actions.js';
import { MCPScreen } from './mcp14.js';
import { FleetScreen112 } from './fleet112.js';
import { routeInfo13,navigation13,hubTitle13,status13,reason13,boundedText13,taskList13,Overview13,capabilityBanner13,taskFilter13 } from "./console13.js";
import { SolutionDraftScreen } from "./solutions12.js";
import { ScheduleScreen } from './schedules10.js';
import { ContextScreen } from "./context09.js";
import { ResourceBoundaryScreen } from "./resource-boundary.js";
import { captureModelReturn, applicableReturn } from "./model-return.js";
import { ModelScreen } from "./models.js";
import { composer08, detail08, accountingHistory97 } from "./task08.js";
import { renderConsoleFrame } from "../components/frame.js";
import { icon } from "../icons.js";
import { captureFormDraft, restoreFormDrafts } from "../state/formDrafts.js";
import { captureRenderContinuity, restoreRenderContinuity, focusRouteHeading } from "../ui/renderContinuity.js";
import { LocalClient, LocalError, escapeText as e, operationKey } from "./client.js";

const client = new LocalClient();
const network=new Network(client,render);
const languages = new LanguageSettings(client,render);
const app = document.getElementById("app");
const popups=new PopupController(document);
const state = { plans: [], drafts: [], tasks: [], history: [], caps: null, saved: null, edit: { text: "", plan: "" }, dirty: false, seq: 0, editor: 0, editorRoute: "", formDrafts: {}, buffer: null, buffers: new Map(), correlation: null, operation: null, busySave: false, busyOp: false, message: "", conflict: null, ready: false, authBusy: false, routeError: "" };
state.taskViews = new Map();
let taskPoll = null;
let sidebarCollapsed = false;
const taskCommands = new Map();
const toolViews09 = new Map();
let navigationGeneration = 0;
const context09 = new ContextScreen(client,render,route,()=>state.editor,transportAuthFailure);
let activeSave = null;
let authAction = null;
function beginAuthAction(){const token={};authAction=token;state.authBusy=true;return token;}
function endAuthAction(token){if(authAction===token){authAction=null;state.authBusy=false;render();}}
let nativeProfileCommand = null;
const modelReturns = new Map();
const answerBuffers08 = new Map();
let modelReturnContext = null;
let modelSelection = null;
let newReturnSelection13=null;
function resultOwner() {
  const session = client.session;
  return { editor: state.editor, navigation: navigationGeneration, route: route(), session, clientEpoch: client.epoch, installation: session?.installation_id, project: session?.project_id, generation: session?.generation, nonce: session?.session_nonce };
}
function ownsSession(owner) {
  return owner.session && client.session === owner.session && client.epoch === owner.clientEpoch
    && client.session.installation_id === owner.installation && client.session.project_id === owner.project && client.session.generation === owner.generation && client.session.session_nonce === owner.nonce;
}
function ownsEditor(owner) { return ownsSession(owner) && state.editor === owner.editor && route() === owner.route; }
function taskBusy(id) { const owner = taskCommands.get(id); return !!owner && ownsSession(owner); }
function finishTaskCommand13(id, owner) {
  if (taskCommands.get(id) !== owner) return;
  taskCommands.delete(id);
  // Retire only this command, then derive availability from the current view.
  // An ABA return owns new data/navigation, never the old response or redirect.
  if (ownsSession(owner) && route() === owner.route && state.ready) render();
}
function ownsNavigation(owner) { return ownsEditor(owner) && navigationGeneration === owner.navigation; }
function ownsSave(owner) { return activeSave === owner && ownsEditor(owner); }
function retireSave() { activeSave = null; state.busySave = false; }
function transportAuthFailure(error, owner) {
  // Current loss is delivered synchronously by LocalClient before any batch
  // settles. Its later catches are handled even after a new session connects.
  return client.isSessionLoss(error);
}
const models = new ModelScreen(client, { render, owner: resultOwner, owns: owner => route() === "models" && ownsNavigation(owner), authFailure: transportAuthFailure, returnContext: () => modelReturnContext });
const privacyUsage=new PrivacyUsageScreen(client,{render,owner:resultOwner,owns:ownsNavigation,auth:transportAuthFailure});
const hubScreen=new HubScreen(client,{render,route,owner:resultOwner,owns:ownsNavigation,auth:transportAuthFailure,open:hash=>{location.hash=hash;}});
const hardResources = new ResourceBoundaryScreen(client,{render,owner:resultOwner,owns:owner=>["resources","diagnostics"].includes(route())&&ownsNavigation(owner),authFailure:transportAuthFailure});
const schedule10 = new ScheduleScreen(client,{render,route,owner:resultOwner,owns:ownsNavigation,auth:transportAuthFailure});
const mcp14 = new MCPScreen(client,{render,route,owner:resultOwner,owns:ownsNavigation,auth:transportAuthFailure});
const solutions12 = new SolutionDraftScreen(client,{render,route,owner:resultOwner,owns:ownsNavigation,auth:transportAuthFailure});
const fleet112 = new FleetScreen112(client,{render,route,owner:resultOwner,owns:ownsNavigation,auth:transportAuthFailure,storage:{setItem:(k,v)=>sessionStorage.setItem(k,v),getItem:k=>sessionStorage.getItem(k),removeItem:k=>sessionStorage.removeItem(k)},text:()=>state.edit.text,clearText:()=>{state.edit={...state.edit,text:''};state.seq++;state.dirty=false;},open:key=>{location.hash='remote/'+encodeURIComponent(key);},compose:()=>{const edit={...state.edit};rememberBuffer();blankEditor();state.edit=edit;state.dirty=Boolean(edit.text||(edit.input_refs||[]).length);state.editorRoute='new';if(route()==='new')render();else location.hash='new';}});
const homeWorkspace = new HomeWorkspace(client, { render, owner: resultOwner, owns: ownsNavigation, auth: transportAuthFailure,
 blocked: () => Boolean(state.correlation || state.busyOp), home: () => { location.hash='home'; },
 modelDraft: (text,id) => client.call('/task-drafts', {method:'POST',body:{id,expected_revision:0,text,route:'answer',context_options:{},input_refs:[],lineage:null}}),
 accept: async (preview, consumed) => { blankEditor(preview); state.editorRoute=route(); consumed(); await operationAction('queue'); }
});
const META = "splime.local.correlation.v1";
const uuid = "[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}";
function route() { return routeInfo13(location.hash).route; }
function canonicalRoute13(){const info=routeInfo13(location.hash);if(info.alias)history.replaceState(null,"",info.hash);return info.route;}
canonicalRoute13();
const overview13 = new Overview13(client,{render,owner:resultOwner,owns:o=>route()==='overview'&&ownsNavigation(o),auth:transportAuthFailure});
client.onSessionLoss = (error, loss) => {
  if (!client.session && client.epoch === loss.invalidatedEpoch) {
    privateGone(error, loss.session);
    if(error.code==='process_restarted')queueMicrotask(()=>recoverSession().catch(showError));
  }
};
let lastRouteHash13=null;
const routePositions13=new Map();
function beginRoute13(){
 if(lastRouteHash13){const workspace=document.querySelector?.('.workspace');routePositions13.set(lastRouteHash13,{x:window.scrollX||0,y:window.scrollY||0,workspace:workspace?.scrollTop||0});if(routePositions13.size>100)routePositions13.delete(routePositions13.keys().next().value);}
 lastRouteHash13=location.hash;
}
function finishRoute13(r,nav){
 if(route()!==r||navigationGeneration!==nav||!client.session)return;
 const query=new URLSearchParams(location.hash.split('?')[1]||'');
 const target=r.startsWith('studio/process/')&&query.has('limit')?document.getElementById('process-limit'):
  r.startsWith('chat/')&&query.get('review_task')==='1'?document.querySelector('[data-chat="solve-studio"]'):null;
 if(target){target.focus();target.scrollIntoView({block:'nearest'});return;}
 focusRouteHeading(document,window);
 const p=routePositions13.get(location.hash);if(p){window.scrollTo?.(p.x,p.y);const workspace=document.querySelector?.('.workspace');if(workspace)workspace.scrollTop=p.workspace;}
}
function storeMeta(value) { try { if (value) sessionStorage.setItem(META, JSON.stringify(value)); else sessionStorage.removeItem(META); } catch { /* server discovery remains supported */ } }
function readMeta() { try { const raw = JSON.parse(sessionStorage.getItem(META)); return raw && raw.installation_id === client.session?.installation_id ? raw : null; } catch { return null; } }
function rememberBuffer(session = client.session) { if (state.dirty && session) {
  state.buffer = { installation_id: session.installation_id, saved: state.saved, edit: { ...state.edit } };
  state.buffers.set(session.installation_id, state.buffer);
} }

function blankEditor(saved = null) { retireSave(); state.uploading=null; state.editor += 1; state.saved = saved; state.edit = { text: saved?.draft.payload.text || "", plan: saved?.launch?.route || saved?.summary?.context.object_version_ids[0] || (supports08()?"rules":""),model_ref:saved?.context_options?.model_ref||null,input_refs:saved?.draft.payload.input_refs||[],lineage:saved?.draft.lineage||null }; state.dirty = false; state.seq += 1; state.conflict = null; state.missingReturn = null; state.formDrafts = {}; }
function supports08() {return state.caps?.capabilities?.task_executor08?.implemented===true;}
function questionKey08(view) {return `${client.session?.installation_id}:${view.task.id}:${view.execution.question?.id}:${view.execution.question?.revision}`;}
const approvedTools = new ApprovedToolsScreen(client,{supported:()=>state.caps?.capabilities?.trusted_local_python?.implemented===true,render,owner:resultOwner,owns:ownsNavigation,query:()=>new URLSearchParams(location.hash.split('?')[1]||'')});
const nativeModels = new NativeModelScreen(client,{supported:()=>state.caps?.capabilities?.trusted_local_python?.implemented===true,legacyDraft:()=>state.editorRoute==='new'||state.editorRoute.startsWith('draft/'),render,owner:resultOwner,owns:ownsNavigation,query:()=>new URLSearchParams(location.hash.split('?')[1]||'')});
const agentScreen = new AgentScreen(client,{manualSkills:()=>state.caps?.capabilities?.agents?.manual_skills===1,sandboxSupported:()=>state.caps?.capabilities?.docker_sandbox?.implemented===true,supported:()=>state.caps?.capabilities?.agents?.implemented===true&&!fleet112.isRemote(),render,route,owner:resultOwner,owns:ownsNavigation,query:()=>new URLSearchParams(location.hash.split('?')[1]||''),open:hash=>{location.hash=hash;}});
const homeActions=new HomeActions(client,{render,owner:resultOwner,owns:ownsNavigation,setupIncomplete:()=>!experience.state?.completed&&!experience.state?.dismissed});
const pythonScreen = new PythonScreen(client,{homeActions,sandboxSupported:()=>state.caps?.capabilities?.docker_sandbox?.implemented===true,registry:()=>state.caps?.capabilities?.registry_functions?.implemented===true,agents:()=>state.caps?.capabilities?.agents?.implemented===true,supported:()=>state.caps?.capabilities?.trusted_local_python?.implemented===true,remote:()=>fleet112.isRemote(),setupIncomplete:()=>!experience.state?.completed&&!experience.state?.dismissed,render,route,owner:resultOwner,owns:ownsNavigation,sort:()=>state.taskSort13,query:()=>new URLSearchParams(location.hash.split('?')[1]||''),open:hash=>{location.hash=hash;}});
const sandboxScreen = new SandboxSettingsScreen(client,{render,owner:resultOwner,owns:ownsNavigation});
const chatScreen=new ChatScreen(client,{fleetChat:()=>state.caps?.capabilities?.fleet_chat?.available===true&&!fleet112.isRemote(),render,owner:resultOwner,owns:ownsNavigation,route,open:hash=>{location.hash=hash;}});
const processAutomation=new ProcessAutomation(client,{render,owner:resultOwner,owns:ownsNavigation,open:hash=>{location.hash=hash;}});
const processScreen=new ProcessScreen(client,{render,route,owner:resultOwner,owns:ownsNavigation,conversationPanel,askResult:c=>{location.hash=workspaceURL(c.chatId,{process_id:c.processId,version:c.version,run_id:c.runId,output:c.outputId}).slice(1);},pinProcess:c=>processAutomation.pin(c),scheduleProcess:c=>processAutomation.schedule(c),processActionsPanel:()=>processAutomation.panel(),open:hash=>{location.hash=hash;}});
const speechDefaults=new SpeechDefaults(client,{render,owner:resultOwner,owns:ownsNavigation});
const experience=new ExperienceScreen(client,{render,python:pythonScreen});
const taskWorkspace=new TaskWorkspace(client,{render,route,owner:resultOwner,owns:ownsNavigation,insert:(text,media=[])=>chatScreen.stage(text,media),runFunction:async(id,values)=>{await pythonScreen.enter('overview');await pythonScreen.stageFunctionInputs(id,values);location.hash='home?function='+encodeURIComponent(id);}});
const palette=new CommandPalette(client);
const codeChoices=new HostCodeChoice(client,{render,owner:resultOwner,owns:ownsNavigation,function:id=>pythonScreen.solutions.find(f=>f.id===id),agentRun:()=>agentScreen.run,refreshAgent:()=>agentScreen.enter(route())});
const originalProposalReview=agentScreen.proposalReview.bind(agentScreen);
agentScreen.proposalReview=p=>originalProposalReview(p)+codeChoices.proposal(p);
const originalSandboxApproval=pythonScreen.sandboxApproval.bind(pythonScreen);
pythonScreen.sandboxApproval=s=>codeChoices.panel(s)+(codeChoices.choice(s.id).placement==='docker'?originalSandboxApproval(s):'');
document.addEventListener('keydown',ev=>{if((ev.metaKey||ev.ctrlKey)&&ev.key.toLowerCase()==='k'){ev.preventDefault();palette.open();}if(ev.key==='/'&&route()==='models'&&!ev.target.matches?.('input,textarea,select')){ev.preventDefault();document.getElementById('task-model-query')?.focus();}});
function privateGone(error, lostSession = null) { languages.reset();network.reset(); processScreen.reset();processAutomation.notice='';processAutomation.error=''; speechDefaults.retire();speechDefaults.draft=null;speechDefaults.profiles=[]; homeActions.reset();privacyUsage.reset();hubScreen.reset(); taskWorkspace.reset();codeChoices.reset();palette.close(); experience.reset();chatScreen.reset();sandboxScreen.reset(); approvedTools.reset(); nativeModels.reset(); pythonScreen.reset(); agentScreen.reset(); authAction=null;state.authBusy=false;state.operationOwner13=null; newReturnSelection13=null;state.targetRead13=null;fleet112.clearSession();overview13.reset(); routePositions13.clear(); modelReturns.clear(); modelReturnContext=null; models.reset(); solutions12.reset(); mcp14.reset(); hardResources.reset(); context09.reset(); schedule10.clearSessionView(); nativeProfileCommand=null; homeWorkspace.reset();state.resources = null; state.resourceEditor = null;state.runtimeCommand=null;state.runtimeMessage=''; resourceRead = null; rememberBuffer(lostSession || client.session); state.busyOp=false; state.resume = state.saved ? { installation_id: state.saved.draft.installation_id, id: state.saved.draft.id } : null; blankEditor(); state.editorRoute = ""; state.ready = false; state.plans = []; state.drafts = []; state.tasks = []; state.taskViews.clear();state.taskFilter13=null;toolViews09.clear(); taskPoll = null; taskCommands.clear(); state.history = [];state.contextWorkspace13=null; state.caps = null; state.formDrafts = {}; state.message = explain(error); if(client.session)client.invalidate(); render(); }
const messages = { process_restarted: "Personal restarted. Reconnecting to the same installation. Saved data is unchanged.", buffer_capacity: "This tab holds eight unsaved drafts from different installations. Save them in their original installations or open another tab. Nothing was discarded.", session_expired: "Open this Personal home with its launcher to connect automatically.", bootstrap_invalid: "The launcher connection expired. Open Personal again.", bootstrap_rate_limited: "Too many launch attempts. Wait a minute, then open Personal again.", connection_lost: "Connection lost. Start Personal on this computer, then check the connection.", identity_mismatch: "This installation changed. Open the intended Personal home with its launcher. Data stays separate.", pin_missing: "That solution version is unavailable. Choose an existing version or save without one.", revision_conflict: "This draft changed elsewhere. Review the saved version before saving yours.", summary_changed: "The launch details changed. Review the saved draft before running.", queue_full: "The queue is full (32 tasks). Close the pending request or wait for room.", receipt_pending: "The outcome is not confirmed. Check the previous request before starting another.", missing_entity: "This item was not found. Return to Tasks.", storage_reserve: "Not enough disk space after the reserve. Check what was saved.", invalid_schema: "Check the request fields. Changes are not confirmed.", input_too_large: "This input is too large. Shorten it; accepted tasks need a separate new task.", csrf_denied: "Your session changed. Refresh Personal and review the saved status before retrying.", stale_response: "An outdated response was ignored.", request_failed: "The action is not confirmed. Check the connection and saved state." };
function explain(err) { return messages[err?.code] || "The action is not confirmed. Check its status again."; }
function showError(error) {
  if (client.isSessionLoss(error) || error.code === "stale_response") return;
  // Unauthenticated bootstrap/probe failures have no authenticated loss event.
  // They never clear a subsequently connected session.
  if (error.status === 401 && client.session) return;
  state.message = explain(error); render();
}
function navLink(id, text) { return `<a href="#${id}" ${route() === id ? 'aria-current="page"' : ""}>${text}</a>`; }
function operationCard() {
  if (!state.correlation) return state.operation?.outcome?.status === "rejected" || state.operation?.outcome?.status === "registration_refused" ? `<section class="local-message" role="status">Request closed without a task: ${e(state.operation.outcome.reason)}. Settlement confirmed. Start a new task explicitly.</section>` : "";
  const registered = state.operation?.outcome.status === "pending";
  return `<section class="local-card" aria-labelledby="intent-heading"><h2 id="intent-heading">${registered ? "Request registered" : "Checking task status"}</h2><p>${interfaceText("Waiting for confirmation. Check the previous request before starting another.")}</p><div class="local-actions"><button class="button secondary" data-action="lookup">${interfaceText("Check status")}</button>${registered ? `<button class=\"button secondary\" data-action=\"resume-admit\">${interfaceText("Continue this request")}</button>` : ""}<button class="button secondary" data-action="close-intent">${interfaceText("Close pending request")}</button></div><p class="local-muted">${interfaceText("Closing this request does not cancel an accepted task. Any existing task will be returned.")}</p></section>`;
}
function restoreCard() { return state.buffer?.installation_id === client.session?.installation_id ? `<section class="local-message"><p>${interfaceText("Unsaved text is held in this tab. It has not been sent.")}</p><button class="button secondary" data-action="restore-buffer">${interfaceText("Restore unsaved text")}</button></section>` : ""; }
function composer() {
  if(fleet112.isRemote())return restoreCard()+fleet112.composer(state.edit.text)+fleet112.offlinePanel();
  if(supports08())return composer08(state,restoreCard(),operationCard(),fleet112.selector());
  const saved = state.saved, summary = saved?.summary;
  return `${fleet112.selector()}${restoreCard()}${operationCard()}<section class="local-card"><h2>${interfaceText("New task")}</h2><p><a href="#models">${interfaceText("Choose model files")}</a> · text stays in this tab; downloading does not change the draft or start a task.</p><form method="post" id="local-composer" class="local-form"><label for="request-text">${interfaceText("text (string)")}<input id="request-text" name="request" type="text" maxlength="32768" value="${e(state.edit.text)}"></label><label for="plan">Options → Solution<select id="plan" name="plan"><option value="">${interfaceText("Save as draft (secondary action)")}</option>${state.plans.map(p => `<option value="${e(p.id)}" ${state.edit.plan === p.id ? "selected" : ""}>${e(p.label)} · ${e(p.id.slice(0, 8))}</option>`).join("")}</select></label><p class="local-muted">${state.plans.length ? "Choose an existing object version. Execution requires a separate explicit start and resource check." : "No solutions are registered. You can save a draft."}</p><p id="save-status" role="status">${state.busySave ? "Saving…" : state.dirty ? "Unsaved changes" : saved?.draft.revision ? `Saved · version ${saved.draft.revision}` : "Draft not saved"}</p>${state.conflict ? `<section class="local-message local-error" role="alert">${e(messages.revision_conflict)}<details><summary>Current saved version ${state.conflict.draft.revision}</summary><p class="local-text">${e(state.conflict.draft.payload.text)}</p></details><p>${interfaceText("Save again explicitly to create a new version with your text.")}</p></section>` : ""}<div class="local-actions"><button id="save-draft" class="button secondary" type="submit" ${state.busySave ? "disabled" : ""}>${interfaceText("Save draft")}</button><button class="button primary local-queue" type="button" data-action="queue" ${!summary || state.dirty || state.busySave || state.busyOp || state.correlation || !state.edit.text.trim() ? "disabled" : ""}>${interfaceText("Queue task")}</button></div></form></section>${summary ? `<section class="local-card"><h2>${interfaceText("Launch details")}</h2><p>${interfaceText("The configured tool receives the exact text argument. This editor does not interpret a request or infer Python arguments.")}</p><p>${interfaceText("Limits: 12 actions, 8,192 tokens, 10 active minutes, 24-hour expiry.")}</p><p>${interfaceText("Task stays queued until execution is explicitly enabled. Saving a draft does not start a task.")}</p><details><summary>${interfaceText("Advanced details")}</summary><p>${interfaceText("Exact Core version:")} <code>${e(summary.context.object_version_ids[0])}</code></p></details></section>` : ""}`;
}
function taskCards() { return taskList13(state.tasks); }
function draftCards() { return state.drafts.length ? `<div class="local-list">${state.drafts.map(d => `<a href="#draft/${e(d.draft.id)}"><strong>${e(d.draft.payload.text.slice(0, 100) || "Empty draft")}</strong><small>Saved version ${d.draft.revision}</small></a>`).join("")}</div>` : `<p class=\"local-muted\">${interfaceText("No saved drafts.")}</p>`; }
function components13(){const w=state.contextWorkspace13;return `<section class="local-card"><h2>${interfaceText("Advanced VM components")}</h2><p>${interfaceText("These components serve Advanced VM requests. Native Functions, Agents and Studio manage their own runtimes. Files, running processes, self-tests and quality checks are separate states. Viewing this page starts nothing.")}</p>${w?w.components.map(c=>`<article><h3>${e(c.component)} ${e(c.version)}</h3><p>Component: ${c.enabled?"enabled":"disabled"}, revision ${e(c.revision)}. Files: ${c.installed?"registered":"unavailable in this installation"}. Process: ${c.runtime_state==='not_running'?"not running":"owner status needs checking"}. See the exact task receipt for quality-check applicability.</p><details><summary>${interfaceText("Exact version and integrity")}</summary><code>${e(c.archive_sha256)}</code></details></article>`).join('')||"<p>No extra components are set up. Compact output is built in; TOON needs its pinned library.</p>":`<p>${interfaceText("Component status is unconfirmed. Refresh to check.")}</p>`}<p><a href="#rules">${interfaceText("Rules, selected sources and operations")}</a>. Disable components in Context to prevent future calls. Policy changes affect new tasks; source revocation prevents new reads. Stop preparation through its task and wait for confirmed completion.</p><p><a href="#models">${interfaceText("Unload model")}</a>: is a separate explicit operation. It does not retry a request or delete the model. Active KV entries require safe model unloading.</p><p>Review index or component deletion in Context. References are checked again; original files and pinned snapshots are retained. Revoking access does not delete files.</p><p>${interfaceText("Experimental LLMLingua/DSPy/RTK (CO-X1) are unavailable. Local MCP clients can use approved solutions within their agreed scope.")}</p></section>`;}
function installationPanel15(){const p=state.installationPlan15;if(!p)return '';const r=p.resource_composition;return `<section class="local-card"><h2>${interfaceText("Local installation")}</h2><p>${p.restore_rebind_required?"History was restored. Reconnect execution explicitly; readiness was not transferred.":"Opening Personal keeps the execution and queue settings."}</p><p>${interfaceText("Use the installed manager to update or back up after owned processes have stopped. Original models and data are kept.")}</p>${r?`<h3>${interfaceText("Advanced VM installation resource plan")}</h3><p>${r.state==='admissible'?"The plan fits the current limits.":"The plan exceeds the limits: "+e(r.reason)}. Reviewing the plan does not start execution or change limits.</p><p>CPU: required ${r.required.cpu_millicores} mCPU, available ${r.available.cpu_millicores}. Memory: ${r.required.memory_bytes} / ${r.available.memory_bytes} bytes; processes ${r.required.processes} / ${r.available.processes}.</p><ul>${r.items.map(x=>`<li>${e(({control:'Local control service',personal_dispatch:'Advanced VM dispatch',docker_sandbox:'Advanced VM sandbox',model_files:'Advanced VM model files'})[x.kind]||x.kind.replaceAll('_',' '))}: ${x.cpu_millicores} mCPU, ${x.memory_bytes} bytes, ${x.processes} processes</li>`).join('')}</ul><p>${interfaceText("Choose a plan and limits that fit. Hard system limits are unavailable.")}</p>`:''}</section>`;}
function diagnostics() { const pythonCapability=state.caps?.capabilities?.trusted_local_python;const setup=pythonCapability&&!pythonCapability.available?`<section class="local-card"><h2>${interfaceText("Python needs setup")}</h2><p>${interfaceText("Open Setup and choose Set up Python to run your own approved functions.")}</p><a class="button secondary" href="#setup">${interfaceText("Open setup")}</a></section>`:'';return setup+installationPanel15()+components13()+`<section class="local-card"><h2>${interfaceText("This installation")}</h2><dl class="local-table"><dt>${interfaceText("Installation")}</dt><dd><code>${e(client.session.installation_id)}</code></dd><dt>${interfaceText("Generation")}</dt><dd><code>${e(client.session.generation)}</code></dd><dt>${interfaceText("Version")}</dt><dd>${e(state.caps?.version)} · HTTP design ${e(state.caps?.http_design_revision)} · storage ${e(state.caps?.storage_schema)}/API${e(state.caps?.storage_design_revision)}</dd></dl><p>${interfaceText("The operating-system account is the trust boundary. This is not a sandbox.")}</p></section>${capabilitiesView(state.caps)}<button class="button secondary" data-action="rotate">${interfaceText("Rotate local session")}</button>`; }
function pageContent() {
  if(['proxy','external-mcp'].includes(route()))return network.page();
  if(privacyUsage.handles(route()))return privacyUsage.page();
  if(hubScreen.handles(route()))return hubScreen.page();
  if(processScreen.handles(route()))return processScreen.page();
  if(taskWorkspace.handles(route()))return taskWorkspace.page();
  if(chatScreen.handles(route()))return chatScreen.page();
  if(route()==='mcp'&&new URLSearchParams(location.hash.split('?')[1]||'').get('tab')==='remote')return `<a class="button secondary" href="#settings/integrations">${interfaceText("Functions and Agents · MCP / Model API")}</a>`+experience.remoteForm();

  if(approvedTools.handles(route()))return approvedTools.page();
  if(nativeModels.handles(route()))return nativeModels.page();
  if(agentScreen.handles(route()))return agentScreen.page(route());
  if(pythonScreen.handles(route()))return pythonScreen.page(route());
  const r = route();
  if(r==='devices')return (state.caps?.capabilities?.fleet_chat?.implemented===true?fleetModelAccess.panel(fleet112):'')+fleet112.page()+experience.serverForm()+`<details><summary>${interfaceText("Advanced device operations and offline grants")}</summary>`+fleet112.offlinePanel()+'</details>';
  if(r.startsWith('remote/'))return fleet112.detail()+fleet112.offlinePanel();
  if(state.targetRead13?.route===r)return `<section class="local-card"><h2>${r.startsWith('draft/')?"Opening draft":"Opening task"}</h2><p role="status">${state.targetRead13.failed?"This item could not be read. Previous input stays in this tab. Return to the list and choose an item.":"Loading the selected item. The previous editor is unavailable."}</p><a href="#tasks">${interfaceText("Back to Tasks")}</a></section>`;
  if (r.startsWith("draft/") && (state.editorRoute !== r || state.saved?.draft.id !== r.slice(6))) {
    const held=state.missingReturn;
    const recoverable=held && held.id===r.slice(6) && held.installation===client.session?.installation_id && held.project===client.session?.project_id;
    return `<section class="local-card"><h2>${interfaceText("Draft not found")}</h2><p>${e(messages.missing_entity)}</p>${recoverable?`<p>The draft was deleted. Your input stays in this tab. Copy it if needed; nothing new is created automatically.</p><label for="missing-draft-text">${interfaceText("Your unsaved input")}</label><textarea id="missing-draft-text" readonly>${e(held.edit.text)}</textarea><p>Selected solution: ${e(held.edit.plan||"No solution")}</p>`:''}<a href="#tasks">${interfaceText("Back to Tasks")}</a></section>`;
  }
  if ((["schedules","inbox"].includes(r)||r.startsWith("schedule/"))) return schedule10.page();
  if(r==="missing")return `<section class="local-card"><h2>${interfaceText("Page not found")}</h2><p>${interfaceText("This address is unavailable. Open Home or choose a page from the menu.")}</p><a href="#overview">${interfaceText("Back to Home")}</a></section>`;
  if (r === "new" || r.startsWith("draft/")) return composer();
  if(r==='sandbox')return sandboxScreen.page();
  if(r==='setup')return setupView({caps:state.caps,resources:state.resources,solutions:homeWorkspace.items,models:state.setupModels,error:state.setupError});
  if (r === "diagnostics") return diagnostics()+resourceDiagnostics();
  if (r === "resources") return (state.caps?.capabilities?.trusted_local_python?.implemented?`<p>${interfaceText("Execution and queue switches apply to Advanced VM tasks. Trusted local functions use code approval and resource checks.")}</p>`:'')+resourcesView(state, resourceFields);
  if(r === "general")return generalView()+speechDefaults.render();
  if(r === "about")return aboutView();
  if (r === "models") return `${state.editorRoute==='new'||state.editorRoute.startsWith('draft/')?`<p class="local-message"><a data-draft-return="true" href="#${e(state.editorRoute)}">${interfaceText("Return to the draft")}</a> · unsaved input stays in this tab</p>`:''}${models.page()}`;
  if (r === "rules") return context09.page();
  if(r === "mcp") return mcp14.page();
  if (r === "solutions" || r.startsWith("solution/")) return solutions12.page();
  if (r.startsWith("task/")) {
    const task = state.tasks.find(t => t.id === r.slice(5));
    if (!task || state.routeError) return `<section class="local-card"><h2>${interfaceText("Task not found")}</h2><p>${e(state.routeError || messages.missing_entity)}</p><a href="#tasks">${interfaceText("Back to Tasks")}</a></section>`;
    const execution = state.taskViews.get(task.id)?.execution;
    if(execution?.capability_version===2)return detail08(state.taskViews.get(task.id),answerBuffers08.get(questionKey08(state.taskViews.get(task.id))),taskBusy(task.id),toolViews09.get(task.id))+`<details class="local-card"><summary>${interfaceText("Advanced history")}</summary>`+taskArchive13(state.taskViews.get(task.id))+taskTimeline13(state.taskViews.get(task.id))+'</details>';
    const labels = { dispatch: "Run allowed tool", retry: "Retry after confirmed failure", cancel: "Request cancellation", reconcile: "Check status" };
    const result = execution?.result;
    return taskArchive13(state.taskViews.get(task.id))+taskTimeline13(state.taskViews.get(task.id))+`<section class="local-card"><h2>${e(taskLabel(task.state))}</h2><p role="status">${e(resourceReason(execution?.reason || task.reason))}</p><p><a href="#resources">${interfaceText("Resources and execution settings")}</a></p><h3>${interfaceText("Inputs")}</h3><p class="local-text">${boundedText13(task.original_request,32768)}</p><div class="local-actions">${(execution?.allowed_actions || []).map(a => `<button class="button secondary" data-action="task-${e(a)}" ${taskBusy(task.id) ? "disabled" : ""}>${e(labels[a])}</button>`).join("")}</div><p class="local-muted">${interfaceText("Execution needs an allowed profile. An acknowledgement does not prove completion. Unknown outcomes block replay.")}</p><h3>${interfaceText("Result")}</h3>${result?.status === "succeeded" ? `<p>The saved file and structure were checked. Model accuracy is unverified. Validation: ${e(result.validation)} · SHA256 ${e(result.artifact.sha256)}</p><pre class="local-text">${boundedText13(JSON.stringify(result.value, null, 2))}</pre>` : `<p>${task.state === "cancel_requested" ? "Waiting for confirmed completion of the stop request." : task.state === "needs_review" ? "The outcome needs checking. Resource use is still held conservatively." : "No successful result is available."}</p>`}<details><summary>${interfaceText("Launch details and history")}</summary><p>${interfaceText("Task:")} <code>${e(task.id)}</code></p><p>Attempt: ${e(execution?.attempt_id || "not created")}; Run: ${e(execution?.run_id || "not created")}</p><p>Version ${task.revision}, events ${task.event_seq}</p><p>Core: ${e(task.context.object_version_ids.join(", "))}</p><p>Action usage: ${task.budget.used_actions}, reserved ${task.budget.reserved_actions}; active time including reserves and unknown usage: ${task.budget.active_ms} ms</p>${accountingHistory97(state.taskViews.get(task.id))}</details><a href="#new">${interfaceText("Create a new task")}</a></section>`;
  }
  if(r==="attention"||r==="queue"){const subset=state.tasks.filter(t=>r==='attention'?['awaiting_input','needs_review','waiting_resources','failed'].includes(t.state):['queued','waiting_resources','running','cancel_requested'].includes(t.state));return `<section class="local-card"><h2>${r==='attention'?"Needs attention":"Queued and running tasks"}</h2><p>${interfaceText("These are the same saved tasks. Open one to choose an available action.")}</p>${state.taskListError13?`<p role="alert">${e(state.taskListError13)}</p>`:""}${taskList13(subset)}<a href="#resources">${interfaceText("Execution settings")}</a></section>`;}
  if (r === "tasks") {const filter=new URLSearchParams(location.hash.split('?')[1]||'').get('filter');return filter==='drafts'?`<section class="local-card"><h2>${interfaceText("Drafts")}</h2><p>Saved Advanced VM requests. These drafts use the existing Advanced VM workflow; native Function drafts are in <a href="#library/functions">Library → Functions</a>.</p>${draftCards()}</section>`:`<section class="local-card"><p>${interfaceText("Advanced VM request history. Native Functions, Agents and Studio are listed in")} <a href="#tasks">${interfaceText("native Tasks")}</a>.</p><h2 class="personal-sr-only">${filter==='attention'?'Needs attention':filter==='running'?'Running tasks':'Tasks'}</h2>${state.taskListError13?`<p role="alert">${e(state.taskListError13)}</p>`:''}${taskFilters13()}<div id="task-results13" aria-live="polite">${filteredTaskCards13()}</div><details class="personal-task-options"><summary>${interfaceText("Task options")}</summary><h2>${interfaceText("Saved drafts")}</h2>${draftCards()}<h2>${interfaceText("Request history")}</h2>${state.history.length?state.history.map(h=>`<p>${h.outcome.status==='accepted'?`<a href="#task/${e(h.outcome.task_id)}">${interfaceText("Accepted task")}</a>`:e(h.outcome.reason||h.outcome.status)} · ${h.settled?'Confirmed':'Check status'}</p>`).join(''):'No request history.'}${fleet112.localTaskLink()}</details></section>`;}

  return homeWorkspace.page(overview13.sources.tasks?.data || state.tasks, {restore:restoreCard(),operation:operationCard()});
}
function page() {
 const extras=route()==='setup'?`<p><button class="button secondary" data-setup="open">${interfaceText("Open setup wizard")}</button></p>`:route()==='mcp'?`<p><a class="button secondary" href="#settings/integrations/mcp">${ui('External MCP servers')}</a> <a class="button secondary" href="#settings/integrations?tab=remote">${ui('Remote models')}</a></p>`:route()==='general'?languages.view()+`<p><button class="button secondary" data-setup="open">${ui('Open setup')}</button></p>`+desktopSettings():'';
 const content=experience.recoveryBanner()+extras+pageContent(),r=route();
 if(r.startsWith('task/')&&!state.targetRead13&&!state.routeError&&state.taskViews.has(r.slice(5)))return masterDetail('<section class="local-card">'+taskFilters13()+filteredTaskCards13()+'</section>',`<a class="personal-detail-back" href="#tasks">${interfaceText("Back to Tasks")}</a>`+content,{selected:true});
 return content;
}
function render() {
  if (!client.session || !state.ready) {
    activityTab(null);
    if(!state.message&&!languages.restored){
      app.innerHTML = `<main class="login-screen"><section class="login-panel"><h1 id="route-title" tabindex="-1">splime Personal</h1><progress aria-label="splime Personal"></progress></section></main>`;
      return;
    }
    app.innerHTML = `<main class="login-screen"><section class="login-panel"><div class="local-brand"><img src="/assets/assets/logo.png" alt="">${interfaceText("splime Personal")}</div><h1 id="route-title" tabindex="-1">${interfaceText("Opening Personal")}</h1>${state.message?`<p class="local-message local-error" role="alert">${e(state.message)}</p><p>${interfaceText("Open this home with")} <code>${interfaceText("splime-personal")}</code> ${interfaceText("or its desktop launcher.")}</p><button class="button secondary" data-action="reconnect">${interfaceText("Check connection")}</button>`:`<p role="status">${interfaceText("Connecting to Personal on this computer…")}</p>`}</section></main>`;
    return;
  }
  const chatScroll=chatScreen.captureScroll();
  const oldSection=app.querySelector(':is(.local-subnav,.local-tabs) [aria-current]')?.getAttribute('href');
  const processScroll=processScreen.captureGraphScroll(app);
  const continuity = captureRenderContinuity(document, window);
  const r=route(),titles={proxy:'Proxy','external-mcp':'External MCP servers',hub:'Hub',privacy:'Privacy & usage',studio:'Studio',runtimes:'Model runtimes',recipes:'Recipes',chat:'Chat',sandbox:'Advanced',setup:'Setup',overview:'Home',tasks:'Tasks',solutions:'Functions',models:'Models',resources:'Resources',diagnostics:'Diagnostics',general:'General',about:'About',rules:'Context',mcp:'Integrations',devices:'Devices',schedules:'Scheduled tasks',inbox:'Inbox',new:'New task',missing:'Page not found'};
  const title=hubTitle13(r)||(r.startsWith('studio/')?({'asr.transcribe':'Transcribe','audio.diarize':'Find speakers','ocr.document':'Read text','vision.describe':'Describe image','tts.speak':'Read aloud','image.remove_background':'Remove background','image.generate':'Create image','image.edit':'Edit image','image.upscale':'Upscale','text.rerank':'Rerank'}[r.slice(7)]||'Studio'):null)||(chatScreen.handles(r)?'Chat':null)||agentScreen.title(r)||pythonScreen.title(r)||titles[r]||(r.startsWith('agent-run/')?'Agent run':r.startsWith('agent/')?'Agent':r.startsWith('task/')?'Task':r.startsWith('solution/')?'Function':r.startsWith('schedule/')?'Schedule':r.startsWith('draft/')?'Draft':'Remote task');
  const source=overview13.sources.resources,life=source?.data?.lifecycle||state.resources?.lifecycle;
  const status=pythonScreen.environment?.state==='ready'?'Python ready':life?.queue_paused?'Paused':life?.execution_enabled?'Execution enabled':'Setup needed';
  const pageTitle=ui(title);
  const sidebarLabel=ui(sidebarCollapsed?'Expand sidebar':'Collapse sidebar');
  const searchLabel=ui('Search Personal');
  const shortcut=/Mac|iPhone|iPad/.test(globalThis.navigator?.platform||'')?'⌘ K':'Ctrl K';
  const pageName=pageTitle+' · splime Personal';
  if(document.title!==pageName)document.title=pageName;
  patchContent(app, renderConsoleFrame({ sidebar:`<aside class="sidebar local-sidebar"><div class="local-brand"><img src="/assets/assets/logo.png" alt="">${interfaceText("splime")} <span class="personal-word">${interfaceText("Personal")}</span></div><nav class="local-nav" aria-label="${ui('Main navigation')}">${navigation13(r).sidebar}</nav><button class="personal-sidebar-toggle" data-action="sidebar-toggle" aria-label="${sidebarLabel}" aria-expanded="${!sidebarCollapsed}">${icon(sidebarCollapsed?'sidebarExpand':'sidebarCollapse')}<span>${sidebarLabel}</span></button></aside>`, topbar:`<header class="local-topbar"><div class="personal-heading"><div class="personal-page-heading"><h1 id="route-title" tabindex="-1">${e(pageTitle)}</h1></div>${r!=='models'?taskWorkspace.activityLink():''}<span class="personal-status">${r!=='overview'&&experience.state&&!experience.state.completed&&!experience.state.dismissed?`<button class="personal-row-link personal-setup-link" data-setup="open">${ui('Finish setup')}</button>`:experience.state?.completed||experience.state?.dismissed?'':ui(status)+(status==='Setup needed'?` · <a href="#setup">${interfaceText("Set up")}</a>`:'')}</span></div><div class="local-actions"><button class="button secondary" data-task-search aria-keyshortcuts="Meta+K Control+K" title="${searchLabel} (${shortcut})"><span>${searchLabel}</span> <kbd>${shortcut}</kbd></button><button class="button secondary" data-action="theme" aria-label="${ui('Change theme')}" title="${ui('Change theme')}">${icon('theme')}</button></div></header>`,content:`<div class="local-stack">${navigation13(r).subnav}${privacyUsage.notice()}${state.message?`<section class="local-message local-error" role="alert">${e(state.message)}</section>`:''}<div class="personal-page-body" ${experience.open?'inert':''}>${page()}</div>${experience.wizard()}</div>` }).replace('class="console-shell"',`class="console-shell personal-density ${sidebarCollapsed?'sidebar-collapsed':''} route-${r.split('/')[0]}" data-render-key="${e(r)}"`),r.startsWith("agent/")?root=>agentScreen.restoreFields(root):undefined);
  processScreen.afterRender(app,processScroll);
  syncFilePickers(app);
  syncControlGeometry(app);
  taskWorkspace.afterRender();
  const currentTab=app.querySelector(':is(.local-subnav,.local-tabs) [aria-current]');
  if(currentTab&&currentTab.getAttribute('href')!==oldSection){
    const strip=currentTab.parentElement;
    if(strip.scrollWidth>strip.clientWidth)strip.scrollLeft+=currentTab.getBoundingClientRect().left-strip.getBoundingClientRect().left-(strip.clientWidth-currentTab.offsetWidth)/2;
  }
  for(const element of app.querySelectorAll('.sidebar,.local-topbar,.personal-page-heading,.local-subnav'))element.inert=experience.open||!!taskWorkspace.wizard||chatScreen.handles(route())&&chatScreen.settingsOpen;
  // These controls survive background Fleet readback as well as explicit
  // commands; distinct action ordinals keep detail and intent reads separate.
  const fleetFocusCounts112=new Map();
  for(const control of app.querySelectorAll?.('[data-fleet-action]')||[]){
    const action=control.dataset.fleetAction;
    if(!/^[a-z-]+$/.test(action))continue;
    const index=fleetFocusCounts112.get(action)||0;fleetFocusCounts112.set(action,index+1);
    if(!control.id)control.id=`fleet112-${action}-${index}`;
  }
  if (route() === state.editorRoute) restoreFormDrafts(state, app);
  restoreRenderContinuity(document, window, continuity);
  activityTab(chatScreen.handles(r)?app:null);
  chatScreen.afterRender(chatScroll);
  popups.sync();
  if(state.resourceEditor?.confirm&&route()==='resources'){const modal=app.querySelector('.personal-dialog');if(modal&&!modal.contains(document.activeElement))modal.focus({preventScroll:true});}
  if (modelSelection?.editor===state.editor) {
    const field=document.getElementById('request-text');
    if (field?.setSelectionRange && modelSelection.range?.every(Number.isInteger)) field.setSelectionRange(...modelSelection.range);
    modelSelection=null;
  }
}
function applyOperation(result, correlation) {
  if (state.correlation && state.correlation.key !== correlation.key) return;
  state.operation = result;
  if (result.settled) { if (state.correlation?.key === correlation.key) state.correlation = null; const saved = readMeta(); if (saved?.key === correlation.key) storeMeta(null); }
}
async function load(isCurrent = () => true) {
  const session = client.session, epoch = client.epoch;
  if (client.session && !state.buffers.has(client.session.installation_id) && state.buffers.size >= 8) throw new LocalError("buffer_capacity", 401);
  const [plans, drafts, tasks, pending, caps, history, recommendations] = await Promise.all([client.call("/plans"), client.call("/drafts"), client.call("/tasks"), client.call("/intents/pending"), client.call("/capabilities"), client.call("/operations"),client.call("/model-recommendations",{method:"POST",body:{purpose:"answer",language:"en",manual:null}}),languages.restore()]);
  if (!session || session !== client.session || epoch !== client.epoch || !isCurrent()) return;
  Object.assign(state, { plans, drafts, tasks, caps, history, recommendations, ready: true });
  privacyUsage.hydrate(client.session?.telemetry);
  await experience.offer();
  state.buffer = state.buffers.get(client.session.installation_id) || null;
  if (state.correlation?.installation_id !== client.session.installation_id) {
    state.correlation = readMeta(); state.operation = null;
  }
  if (pending.correlation) { state.correlation = { installation_id: client.session.installation_id, ...pending.correlation }; storeMeta(state.correlation); applyOperation(pending.operation, state.correlation); }
}
async function navigate() {
  canonicalRoute13();beginRoute13();
  navigationGeneration += 1; processScreen.remember();processScreen.retire();speechDefaults.retire();homeActions.retire();privacyUsage.retire();hubScreen.retire(); taskWorkspace.retire();palette.close();chatScreen.retire();approvedTools.retire(); nativeModels.retire(); pythonScreen.retire(); agentScreen.retire(); fleet112.retire(); models.retire(); solutions12.retire(); mcp14.retire(); context09.retire(); overview13.retire();
  const nav13=navigationGeneration;state.targetRead13=null;
  taskPoll = null;
  const r = route();
  resourceRead = null;
  network.reset();
  if(['proxy','external-mcp'].includes(r)){await network.enter(r);finishRoute13(r,nav13);return;}
  if(privacyUsage.handles(r)){await privacyUsage.enter();finishRoute13(r,nav13);return;}
  if(hubScreen.handles(r)){await hubScreen.enter(r);finishRoute13(r,nav13);return;}
  if(chatScreen.handles(r)){if(!client.session){render();return;}await chatScreen.enter(r);finishRoute13(r,nav13);return;}
  if(r==='mcp'&&new URLSearchParams(location.hash.split('?')[1]||'').get('tab')==='remote'){await experience.loadProviders();finishRoute13(r,nav13);return;}
  if(r==='general'){try{state.desktop=await client.call('/desktop');}catch{state.desktop=null;}if(client.session)await speechDefaults.enter();}
  if(r==='devices'||r.startsWith('remote/')){if(!client.session){render();return;}rememberBuffer();await fleet112.enter(r.startsWith('remote/')?r.slice(7):null);if(route()===r&&navigationGeneration===nav13){render();finishRoute13(r,nav13);}return;}
  if(r==='sandbox'){if(!client.session){render();return;}await sandboxScreen.enter();finishRoute13(r,nav13);return;}
  if (r === "resources") { state.resourceEditor = null; state.resourceTicks = 0; await Promise.all([refreshResources(true),hardResources.refresh()]); finishRoute13(r,nav13);return; }
  // Read-only refresh of this same editor does not retire its committed Save.
  if (activeSave && activeSave.route !== r) retireSave();
  if (!client.session) { retireSave(); render(); return; }
  rememberBuffer();
  if(approvedTools.handles(r)){await approvedTools.enter();if(route()===r&&navigationGeneration===nav13){render();finishRoute13(r,nav13);}return;}
  if(processScreen.handles(r)){await processScreen.enter();if(route()===r&&navigationGeneration===nav13){render();finishRoute13(r,nav13);}return;}
  if(taskWorkspace.handles(r)){await taskWorkspace.enter(r);if(route()===r&&navigationGeneration===nav13){render();finishRoute13(r,nav13);}return;}
  if(nativeModels.handles(r)){await nativeModels.enter();if(route()===r&&navigationGeneration===nav13){render();finishRoute13(r,nav13);}return;}
  if(agentScreen.handles(r)){await agentScreen.enter(r);if(route()===r&&navigationGeneration===nav13){render();finishRoute13(r,nav13);}return;}
  if(pythonScreen.handles(r)){if(r==='overview'){const [chats]=await Promise.all([client.call('/chats'),homeActions.enter()]);pythonScreen.recentChats=chats;}await pythonScreen.enter(r);if(pythonScreen.handles(r)){if(route()===r&&navigationGeneration===nav13){render();finishRoute13(r,nav13);}return;}}
  if ((["schedules","inbox"].includes(r)||r.startsWith("schedule/"))) { await schedule10.enter(); if(route()===r&&navigationGeneration===nav13){render();finishRoute13(r,nav13);}return; }
  if(r === "mcp") { await mcp14.enter(); if(route()===r&&navigationGeneration===nav13){render();finishRoute13(r,nav13);}return; }
  if (r === "solutions" || r.startsWith("solution/")) { await solutions12.enter(r); if(route()===r&&navigationGeneration===nav13){render();finishRoute13(r,nav13);}return; }
  if(r==='models'||r==='rules'){
    const field=document.getElementById('request-text');
    modelReturnContext=null;
    if(field&&!state.saved&&state.editorRoute==='new')newReturnSelection13={editor:state.editor,range:[field.selectionStart,field.selectionEnd]};
    if (field && state.saved) {
      const snap=captureModelReturn(client.session,state.saved,state.edit,state.dirty,state.editor,field);
      const key=`${snap.installation}:${snap.project}:${snap.id}`;
      if (!modelReturns.has(key) && modelReturns.size>=16) { state.message="Save open drafts first. The return buffer is full."; render(); return; }
      modelReturns.set(key,snap);
      if(r==='models')modelReturnContext={draft_id:snap.id,draft_revision:snap.revision,editor_generation:snap.editor};
    }
    if(r==='rules')await context09.enter(state.editorRoute);else await models.enter();
    if(route()===r&&navigationGeneration===nav13){render();finishRoute13(r,nav13);}return;
  }
  if(r==='setup'){
   const owner=resultOwner();state.setupError='';
   const results=await Promise.allSettled([client.call('/resources'),client.call('/models'),homeWorkspace.enter()]);
   if(!ownsNavigation(owner))return;
   if(results.some(x=>x.status==='rejected'&&transportAuthFailure(x.reason,owner)))return;
   state.resources=results[0].status==='fulfilled'?results[0].value:null;
   state.setupModels=results[1].status==='fulfilled'?results[1].value:null;
   if(results.some(x=>x.status==='rejected'))state.setupError='Some setup information could not be read. Refresh this page to check again.';
   render();finishRoute13(r,nav13);return;
  }
  if(r==='diagnostics'){await Promise.all([refreshResources(false),hardResources.refresh()]);const owner=resultOwner();try{const [value,installation,caps]=await Promise.all([client.call('/context-workspace'),client.call('/installation-plan'),client.call('/capabilities')]);if(ownsNavigation(owner)){state.contextWorkspace13=value;state.installationPlan15=installation;state.caps=caps;}}catch(err){if(transportAuthFailure(err,owner)||!ownsNavigation(owner))return;state.contextWorkspace13=null;}render();finishRoute13(r,nav13);return;}
  if(r==='overview'){await Promise.all([overview13.enter(),homeWorkspace.enter()]);if(route()===r&&navigationGeneration===nav13){render();finishRoute13(r,nav13);}return;}
  if(r==='tasks'||r==='attention'||r==='queue'){
   const owner=resultOwner();try{const archived=r==='tasks'&&new URLSearchParams(location.hash.split('?')[1]||'').get('archive')==='true';const tasks=await client.call('/tasks?archived='+archived);if(!ownsNavigation(owner))return;state.tasks=tasks;state.taskListError13='';}
   catch(err){if(transportAuthFailure(err,owner)||!ownsNavigation(owner))return;state.taskListError13="Could not refresh tasks. The previous list may be incomplete.";}
   render();finishRoute13(r,nav13);return;
  }
  const owner = resultOwner();
  state.routeError = "";
  if (r === "new" && state.editorRoute !== r) { const resumed = state.resume?.installation_id === client.session.installation_id ? state.drafts.find(d => d.draft.id === state.resume.id) : null; blankEditor(resumed || null); owner.editor = state.editor; state.editorRoute = r; state.resume = null; }
  if(r==='new'&&newReturnSelection13?.editor===state.editor){modelSelection=newReturnSelection13;newReturnSelection13=null;}
  const returningKey=`${client.session.installation_id}:${client.session.project_id}:${r.slice(6)}`;
  if (r.startsWith("draft/") && (state.editorRoute !== r || modelReturns.has(returningKey))) {
    const returnSnapshot=modelReturns.get(returningKey);
    const readSeq=state.seq;state.targetRead13={route:r};render();
    try {
      const view = await client.call(`/drafts/${r.slice(6)}`);
      if (!ownsNavigation(owner) || state.seq!==readSeq) return;
      const returning=modelReturns.get(`${client.session.installation_id}:${client.session.project_id}:${view.draft.id}`);
      state.targetRead13=null;blankEditor(view); owner.editor = state.editor; state.editorRoute = r;
      if (applicableReturn(returning,client.session,view)) {
        if (returning.dirty || returning.revision===view.draft.revision) { state.edit={...returning.edit}; state.dirty=returning.dirty; }
        if (returning.revision!==view.draft.revision && returning.dirty) {
          state.conflict=view; state.message="This draft changed elsewhere. Your unsaved input is kept; review the saved version before saving.";
        }
        modelSelection={editor:state.editor,range:returning.selection};
        modelReturns.delete(`${returning.installation}:${returning.project}:${returning.id}`);
      }
    } catch (err) {
      if (transportAuthFailure(err, owner) || !ownsNavigation(owner)) return;
      if (err.status !== 404) { state.targetRead13={route:r,failed:true};showError(err); return; }
      if (state.seq!==readSeq) return;
      state.targetRead13=null;blankEditor(); owner.editor = state.editor; state.editorRoute = ""; state.routeError = messages.missing_entity;
      if (returnSnapshot && returnSnapshot.installation===client.session.installation_id && returnSnapshot.project===client.session.project_id && returnSnapshot.id===r.slice(6)) {
        state.missingReturn=returnSnapshot;
        modelReturns.delete(returningKey);
      }
    }
  }
  if (r.startsWith("task/")) {
    state.targetRead13={route:r};render();
    try {
      const value = await client.call(`/tasks/${r.slice(5)}`);
      if (!ownsNavigation(owner)) return;
      state.targetRead13=null;applyTask(value);
      observeTask(owner);
    } catch (err) {
      if (transportAuthFailure(err, owner) || !ownsNavigation(owner)) return;
      if (err.status !== 404) { state.targetRead13={route:r,failed:true};showError(err); return; }
      state.targetRead13=null;state.routeError = messages.missing_entity;
    }
  }
  if (!ownsNavigation(owner)) return;
  render(); finishRoute13(r,nav13);
}
// Resource policy has its own editor/command/read owners. No allocator authority in browser.
const resourceBuffers = new Map();
let resourceRead = null;
const resourceFields = { memory_cap_bytes: ["memory-cap", 2 ** 30], cpu_millicores: ["cpu-cap", 1000], processes: ["process-cap", 1], disk_reserve_bytes: ["disk-reserve", 2 ** 30], os_reserve_bytes: ["os-reserve", 2 ** 30],model_cpu_threads:["model-threads",1],gpu_use:["gpu-use",null],gpu_layers:["gpu-layers",1],gpu_device:["gpu-device",1],model_storage_quota_bytes:["model-storage-quota",2**30],model_context_tokens:["model-context",1],model_slots:["model-slots",1],model_resident_limit:["model-residents",1] };
function resourceValues(limits) { const defaults={model_cpu_threads:state.resources?.launch_preferences?.model_cpu_threads||1,gpu_use:'auto',gpu_layers:-1,gpu_device:-1,model_context_tokens:4096,model_slots:1,model_resident_limit:0,model_storage_quota_bytes:64*2**30};return Object.fromEntries(Object.entries(resourceFields).map(([k, [, factor]]) => [k, factor===null?limits[k]||defaults[k]:resourceDisplay(limits[k]??defaults[k],factor)])); }
function resourceCorrelation13(editor,save=false){
 const x=client.session;if(!x)return;const key='splime.native13.intent:'+x.installation_id+':'+x.project_id+':'+x.owner_id;
 try{if(save){if(editor.pending)sessionStorage.setItem(key,JSON.stringify(editor.pending));else sessionStorage.removeItem(key);return;}
 const v=JSON.parse(sessionStorage.getItem(key)),b=v?.body;
 if(v&&['policy','lifecycle'].includes(v.kind)&&b?.schema_version===1&&/^[0-9a-f-]{36}$/.test(b.operation_id)&&Number.isSafeInteger(b.expected_revision)&&b.expected_revision>0&&((v.kind==='policy'&&Object.keys(b).sort().join(',')==='expected_revision,limits,operation_id,schema_version'&&Object.keys(b.limits||{}).every(k=>Object.hasOwn(resourceFields,k))&&['memory_cap_bytes','cpu_millicores','processes','disk_reserve_bytes','os_reserve_bytes'].every(k=>Number.isSafeInteger(b.limits[k]))&&Object.entries(b.limits).every(([k,n])=>k==='gpu_use'?['off','auto','on'].includes(n):Number.isSafeInteger(n)&&n>=(['gpu_layers','gpu_device'].includes(k)?-1:0)))||(v.kind==='lifecycle'&&Object.keys(b).sort().join(',')==='action,expected_revision,operation_id,schema_version'&&['start','stop','pause','resume'].includes(b.action))))editor.pending={kind:v.kind,body:b,seq:0};
 }catch{}
}
function resourceEditor(data) {
  const installation = client.session.installation_id;
  let editor = resourceBuffers.get(installation);
  if (!editor) {
    if (resourceBuffers.size >= 8) throw new LocalError("buffer_capacity", 409);
    editor = { installation, values: resourceValues(data.policy.limits), revision: data.policy.revision, dirty: false, seq: 0, command: null, pending: null, message: "", preset: data.policy.revision===1&&data.policy.limits.model_cpu_threads!=null?"balanced":null };
    resourceCorrelation13(editor);resourceBuffers.set(installation, editor);
  }
  return editor;
}
function resourceInfo() {
  const r = state.resources;
  if (!r) return "Resource data is unavailable.";
  const gib = bytes => bytes == null ? "unknown" : `${(bytes / 2 ** 30).toFixed(3)} GiB`;
  const life = r.lifecycle;
  if(state.caps?.capabilities?.execution_profile09?.mode!=='native_admission_monitoring')return resourceLifecycleInfo15(life);
  const age = Math.max(0, Date.now() / 1000 - r.inventory.sampled_at);
  const sampleState = age <= r.inventory.max_age_seconds ? "current" : "outdated; availability is unconfirmed";
  const profile11=r.admission11;
  const admission11=profile11?`<section class="local-card"><h3>${interfaceText("Task and model admission")}</h3><p>${profile11.profile.parallel_qualified?`A tested configuration is selected: up to ${e(profile11.profile.computing_tasks)} computing Tasks, up to ${e(profile11.profile.resident_models)} loaded models, one request per model and one trusted tool. Check current readiness separately.`:"Sequential configuration: one computing task, one request and one loaded model. Additional concurrency is unavailable."} Resource checks and monitoring; no OS hard cap.</p><p>Queue: up to ${e(profile11.profile.queue_bound)}, quota per scope ${e(profile11.profile.scope_quota)}, priority 0–2, deadline at most 30 seconds, aging 5 seconds, at most two bypasses. Pending policy drain: ${profile11.pending_policy_drain?"yes":"no"}.</p><ul>${profile11.allocations.slice(0,12).map(a=>`<li>${e(a.role)} · ${e(a.state)} · ${e(a.reason)} · waiting ${a.queue_ms==null?"timing unknown":`${e(a.queue_ms)} ms`}; deadline ${e(new Date(a.deadline*1000).toISOString())}</li>`).join('')||`<li>${interfaceText("No requests yet")}</li>`}</ul></section>`:'';
  return `${admission11}<p>Limit: ${e(gib(r.policy.limits.memory_cap_bytes))}; reserved: ${e(gib(r.usage.reserved_memory_bytes))}; observed owned memory: ${e(gib(r.usage.observed_owned_bytes))}.</p><p>Accounted memory without double-counting RSS and reserves: ${e(gib(r.usage.committed_memory_bytes))}. ${r.over_limit ? "Above the limit: new actions wait; running work continues." : "Resources are checked again before each new action."}</p><p>Sample age: ${e(age.toFixed(1))} s · ${e(sampleState)}. ${state.resourceTicks === 0 ? "Automatic observation ended. Refresh to check again." : ""} Available memory: ${e(gib(r.inventory.readings.available_memory.value))} (${e(r.inventory.readings.available_memory.kind)}, ${e(r.inventory.readings.available_memory.source)}). Memory pressure: ${e(r.inventory.readings.memory_pressure.value ?? "unknown")}.</p><p>Enforcement: ${e(r.enforcement_grade)} — resource checks and monitoring, not a hard RAM cap or sandbox. Policy version ${r.policy.revision}.</p><p>Advanced VM execution: ${life.execution_enabled ? "enabled" : life.drain === "draining" ? "stopping: waiting for owned work to finish" : "stopped"}. Queue: ${life.queue_paused ? "paused" : "new work allowed"}. Barrier: ${e(life.barrier)}. Unfinished actions: ${life.already_starting_running.length + (life.preparing_actions?.length || 0)}.</p>${r.waiting.length ? `<p>Waiting: ${r.waiting.map(w => e(resourceReason(w.reason))).join("; ")}. Start time is unknown.</p>` : ""}`;
}
function resourceReason(code) { return ({ configured_memory_cap: "Configured memory limit is too low", external_memory_headroom: "Not enough free memory", disk_reserve: "Not enough free disk space after the reserve", queue_paused: "Queue paused", execution_disabled: "Execution stopped", telemetry_stale: "Resource data is outdated", telemetry_unknown: "Resource data is unknown", fairness_head_wait: "Waiting for an earlier action", admitted_capacity: "Action capacity reached. Wait or cancel work that has not started", legacy_queue_overflow_requires_renew: "Previous queue capacity was reached. Start explicitly after room is available", resource_wait_expired: "Resource wait expired. Continue explicitly when ready" })[code] || code; }
function resourceLifecycleInfo15(life){
 return life?`<p>Advanced VM execution: ${life.execution_enabled?"enabled; each action still needs a resource check":life.drain==='draining'?"stopping: waiting for owned work to finish":"stopped"}. Queue: ${life.queue_paused?"paused":"new work allowed"}. Barrier: ${e(life.barrier)}. Unfinished actions: ${life.already_starting_running.length+(life.preparing_actions?.length||0)}.</p>`:`<p>${interfaceText("Execution status is unknown. Refresh to check.")}</p>`;
}
function resourceLifecycleControls15(life,editor){
 return `${life?`<button id="resource-execution-control" class="button primary" data-action="res-${life.execution_enabled?'stop':'start'}">${life.execution_enabled?"Stop execution":"Enable execution"}</button><button id="resource-queue-control" class="button secondary" data-action="res-${life.queue_paused?'resume':'pause'}">${life.queue_paused?"Resume queue":"Pause queue"}</button>`:''}<button class="button secondary" data-action="res-refresh">${interfaceText("Refresh resources")}</button>${editor?.pending?`<button class=\"button secondary\" data-action=\"res-check\">${interfaceText("Check previous change")}</button><button class=\"button secondary\" data-action=\"res-retry\">${interfaceText("Retry previous change")}</button>`:''}<p role="status">${e(editor?.message)}</p>`;
}
function resourceDiagnostics() {
 const profile=state.caps?.capabilities?.execution_profile09;
 const life=state.resources?.lifecycle,editor=state.resourceEditor;
 const notice=`<section class="local-card"><h2>${interfaceText("Execution mode")}</h2><p>${e(profile?.notice)}</p><p>${e(profile?.mode)} · version ${e(profile?.revision)}</p><p>Strict Host: unavailable; there is no automatic fallback.</p></section>`;
 const fields={memory_cap_bytes:"splime memory, GiB",cpu_millicores:"CPU-time, CPU equivalents",processes:"Processes and threads",disk_reserve_bytes:"Disk reserve, GiB",os_reserve_bytes:"OS memory reserve, GiB"};
 const form='';
 if(profile?.mode!=='native_admission_monitoring')return notice+`<section class="local-card"><h2>${interfaceText("Preparation limits")}</h2><p>${interfaceText("Saving limits does not select a runtime or start work. Choose the runtime explicitly after saving.")}</p>${form}</section>`+`<section class="local-card"><h2>${interfaceText("Execution and queue")}</h2><div id="resource-info">${resourceLifecycleInfo15(life)}</div>${resourceLifecycleControls15(life,editor)}<p>${interfaceText("Enabling execution keeps the chosen runtime and separate queue pause. It does not prepare components.")}</p></section><section class="local-card"><h2>Execution settings → Choose environment</h2><p>${interfaceText("Resource checks and existing permissions remain. There is no OS hard cap. Stop execution and resolve active or unknown effects before changing the runtime.")}</p><button class="button secondary" data-action="native-profile">${nativeProfileCommand?"Check the previous selection":"Choose resource checks and usage tracking"}</button></section>`+hardResources.render();
 const modelKey=new URLSearchParams(location.hash.split('?')[1]||'').get('model');
 const model=modelKey?`<p>${interfaceText("Selected model:")} <code>${e(modelKey.slice(0,256))}</code>. Separate model OS limits are unavailable in this mode. Shared resource checks apply. Manage files and settings in the <a href="#models">${interfaceText("model catalog")}</a>.</p>`:'';
 return notice+`<section class="local-card"><h2>${interfaceText("Resource checks and usage")}</h2><button class="button secondary" data-runtime-force>${interfaceText("Force stop model")}</button><div id="resource-info">${resourceInfo()}</div>${life?`<button id="resource-execution-control" class="button secondary" data-action="res-${life.execution_enabled?'stop':'start'}">${life.execution_enabled?"Stop execution":"Enable execution"}</button><button id="resource-queue-control" class="button secondary" data-action="res-${life.queue_paused?'resume':'pause'}">${life.queue_paused?"Resume queue":"Pause queue"}</button>`:''}<button class="button secondary" data-action="res-refresh">${interfaceText("Refresh resources")}</button>${editor?.pending?`<button class=\"button secondary\" data-action=\"res-check\">${interfaceText("Check previous change")}</button><button class=\"button secondary\" data-action=\"res-retry\">${interfaceText("Retry previous change")}</button>`:''}<p role="status">${e(editor?.message)}</p><p>${interfaceText("These are admission settings, not OS hard caps. Saving does not resume the queue or restart finished tasks.")}</p>${model}${form}</section>${mediaStorageView(state.resources?.media_storage,state.mediaCleanup)}<details class="local-card"><summary>Advanced → Per-model and system limits</summary>${hardResources.render()}</details>`;
}

function syncResourceControls() {
  const editor = state.resourceEditor, life = state.resources?.lifecycle;
  if (!editor || !life) return;
  const controls = [
    ["resource-queue-control", life.queue_paused ? "resume" : "pause", life.queue_paused ? "Resume queue" : "Pause queue"],
    ["resource-execution-control", life.execution_enabled ? "stop" : "start", life.execution_enabled ? "Stop execution" : "Enable execution"],
  ];
  for (const [id, action, label] of controls) {
    const button = document.getElementById(id);
    if (!button) continue;
    button.dataset.action = `res-${action}`;
    if (button.textContent !== label) button.textContent = label;
    button.disabled = Boolean(editor.command || editor.pending);
  }
}
async function refreshResources(renderPage = false) {
  const owner = resultOwner(), token = {};
  if (!owner.session || !["resources","diagnostics"].includes(route())) return;
  resourceRead = token;
  try {
    const data = await client.call("/resources");
    if (resourceRead !== token || !ownsNavigation(owner)) return;
    state.resources = data;
    if (!state.resourceEditor) state.resourceEditor = resourceEditor(data);
    const editor = state.resourceEditor;
    if (!editor.dirty && !editor.pending && !editor.command && editor.revision !== data.policy.revision) { editor.revision = data.policy.revision; editor.values = resourceValues(data.policy.limits); renderPage = true; }
    if (renderPage) render();
    else { const info = document.getElementById("resource-info"); if (info) { info.innerHTML = resourceInfo(); syncResourceControls(); } else if (route() === "resources") render(); }
  } catch (err) {
    if (transportAuthFailure(err, owner) || resourceRead !== token || !ownsNavigation(owner)) return;
    if (state.resourceEditor) state.resourceEditor.message = "Could not refresh resources. Previous data does not confirm availability.";
    showError(err);
  }
}
function resourceInput() {
  const editor = state.resourceEditor;
  if (!editor) return;
  for (const [key, [id]] of Object.entries(resourceFields)) { const field = document.getElementById(id); if (field) editor.values[key] = field.value; }
  editor.seq++; editor.dirty = true;editor.errors={};editor.confirm=null;editor.preset=null;
  const status = document.getElementById("resource-save-status"); if (status) status.textContent = ui("Unsaved changes");
}
function acceptResourceReceipt(receipt, operation, editor) {
  if (receipt.operation_id !== operation.body.operation_id || receipt.kind !== operation.kind || receipt.schema_version !== 1) throw new LocalError("receipt_pending", 503);
  if (operation.kind === "policy") {
    editor.revision = receipt.result.revision;
    if (editor.seq === operation.seq) { editor.values = resourceValues(receipt.result.limits); editor.dirty = false; }
  }
  if (editor.pending === operation) editor.pending = null;resourceCorrelation13(editor,true);
  editor.message = editor.dirty ? "The previous change is confirmed. New input is unsaved." : "Saved.";
}
async function mutateResource(action) {
  const editor = state.resourceEditor, owner = resultOwner();
  if (!editor || !ownsNavigation(owner) || editor.command) return;
  if (editor.pending && !["check","retry"].includes(action)) return;
  const command = {};
  editor.command = command; resourceRead = null;
  const current = () => ownsNavigation(owner) && state.resourceEditor === editor && editor.command === command;
  try {
    if (action === "check") {
      const operation = editor.pending;
      if (!operation) return;
      const receipt = await client.call(`/resource-operations/${encodeURIComponent(operation.body.operation_id)}`);
      if (!current()) return;
      acceptResourceReceipt(receipt, operation, editor);
    } else {
      let body, kind;
      if(action==='retry'){if(!editor.pending)return;({body,kind}=editor.pending);}
      else if (action === "save" || action === 'confirm-save') {
        editor.errors={};
        const limits = {};
        for(const [key,[,factor]]of Object.entries(resourceFields)){
          const raw=String(editor.values[key]).trim();
          const n=limits[key]=factor===null?raw:resourceQuantity(raw,factor);
          if(key==='gpu_use'){if(!['off','auto','on'].includes(raw))editor.errors[key]='Choose Off, Auto or On.';continue;}
          if(key==='model_resident_limit'&&n>8)editor.errors[key]='Use 0 for Auto or a limit from 1 to 8.';
          if(!Number.isSafeInteger(n)||n<(['gpu_layers','gpu_device'].includes(key)?-1:0)||(['memory_cap_bytes','cpu_millicores','processes','model_cpu_threads'].includes(key)&&n===0))editor.errors[key]='Enter a valid number in the stated units.';
        }
        if(Object.keys(editor.errors).length){editor.message="Nothing was sent. Correct the marked fields.";editor.focusError=resourceFields[Object.keys(editor.errors)[0]][0];return;}

        if (Object.entries(limits).some(([k,n]) => k==='gpu_use'?!['off','auto','on'].includes(n):!Number.isSafeInteger(n)||n<(['gpu_layers','gpu_device'].includes(k)?-1:0)))throw new LocalError('invalid_schema',400);
        const lower=reducesLimitsBelowUse(limits,state.resources);
        if(action==='confirm-save'){const confirmation=editor.confirm;if(!confirmation||confirmation.seq!==editor.seq||confirmation.revision!==editor.revision||JSON.stringify(confirmation.limits)!==JSON.stringify(limits)){editor.confirm=null;editor.message='The inputs changed. Review and save again.';return;}editor.confirm=null;}
        else if(lower){editor.confirm={seq:editor.seq,revision:editor.revision,limits};return;}

        kind = "policy"; body = { schema_version: 1, operation_id: operationKey(), expected_revision: editor.revision, limits };
      } else { kind = "lifecycle"; body = { schema_version: 1, operation_id: operationKey(), expected_revision: state.resources.lifecycle.revision, action }; }
      const operation = action==='retry'?editor.pending:{ kind, body, seq: editor.seq };
      editor.pending = operation;resourceCorrelation13(editor,true); editor.message = "Saving…"; render();
      const receipt = await client.call(kind === "policy" ? "/resource-policy" : "/execution", { method: kind === "policy" ? "PATCH" : "POST", body });
      if (!current()) return;
      acceptResourceReceipt(receipt, operation, editor);
    }
    await refreshResources(false);
  } catch (err) {
    if (transportAuthFailure(err, owner) || !current()) return;
    if ([400,403,409,412,422].includes(err.status)&&['invalid_schema','scope_denied','revision_conflict','resource_policy_invalid'].includes(err.code) && action !== 'check') {
      editor.pending = null;
      await refreshResources(false);
      if (!current()) return;
      if (err.status === 412 && state.resources) editor.revision = state.resources.policy.revision;
      editor.message = err.status === 412 ? "Settings changed elsewhere. Your input is kept; compare current limits before saving again." : `${ui("Change rejected")} · ${explain(err)}`;
    } else editor.message = "The outcome is unknown. Check the previous save before sending another.";
  } finally {
    if (editor.command === command) { editor.command = null;resourceCorrelation13(editor,true); if (ownsNavigation(owner) && state.resourceEditor === editor){render();if(editor.focusError){document.getElementById(editor.focusError)?.focus();editor.focusError=null;}}
      else if (client.session === owner.session && client.epoch === owner.clientEpoch && route() === "resources" && state.resourceEditor === editor) {
        // An ABA navigation may redisplay this editor while its old response is
        // retired. Retire only the spinner; never apply that response payload.
        for (const button of app.querySelectorAll("#resource-policy button, [data-action^='res-']")) button.disabled = Boolean(editor.pending) && button.dataset.action !== "res-check" && button.dataset.action !== "res-refresh";
      } }
  }
}

function taskTimeline13(view){if(!view)return '';return `<details class="local-card"><summary>Technical details → Checks and events</summary><h3>${interfaceText("Task criteria")}</h3><pre>${boundedText13(JSON.stringify(view.task.criteria,null,2))}</pre><p>${interfaceText("Accepted model, policy and solution versions are kept. New defaults do not change them.")}</p><pre>${boundedText13(JSON.stringify(view.task.context,null,2))}</pre><h3>${interfaceText("Recent saved events")}</h3>${view.timeline_partial?`<p>${interfaceText("Showing the latest 25 events, not the complete log.")}</p>`:''}<ol>${(view.timeline||[]).map(r=>`<li>Event ${e(r.seq)} ${r.at?e(r.at):''}<details><summary>${interfaceText("Technical event type")}</summary>${e(r.kind)}</details></li>`).join('')}</ol></details>`;}
function taskArchive13(view){
 const a=view?.archive;if(!a)return '';
 return `<section class="local-card"><h2>${a.archived?"Archived task":"Attempts / More actions"}</h2><p>${interfaceText("Archiving keeps results and never starts work. Active work or unresolved holds prevent archiving.")}</p><button class="button secondary" data-action="archive-task13" ${!a.allowed||taskBusy(view.task.id)?'disabled':''}>${a.archived?"Restore from archive":"Archive task"}</button></section>`;
}
function taskFilters13(){
 const params=new URLSearchParams(location.hash.split('?')[1]||''),archived=params.get('archive')==='true';
 state.taskFilter13=state.taskFilter13||{search:'',status:'all'};
 return `<div class="personal-task-filters"><label class="personal-sr-only" for="task-search13">${interfaceText("Search tasks")}</label><input type="search" id="task-search13" placeholder="${interfaceText("Search tasks")}" maxlength="256" value="${e(state.taskFilter13.search)}"><label class="personal-sr-only" for="task-state13">${interfaceText("Status")}</label><select id="task-state13">${['all','queued','waiting_resources','running','awaiting_input','needs_review','succeeded','failed','cancelled','expired'].map(x=>`<option value="${x}" ${state.taskFilter13.status===x?'selected':''}>${x==='all'?"All statuses":e(status13(x))}</option>`).join('')}</select><details><summary>${interfaceText("List options")}</summary><p><a href="#tasks">${interfaceText("Task history")}</a> · <a href="#tasks?archive=true">${interfaceText("Archive")}</a></p><p>${archived?"Archive: finished tasks only.":"Active history includes unresolved work and tasks needing attention."} Search covers the latest 100 tasks returned by the server.</p></details></div>`;
}
function filteredTaskCards13(){const params=new URLSearchParams(location.hash.split('?')[1]||'');const filter=params.get('filter'),tasks=state.tasks.filter(t=>filter==='attention'?attentionStates.includes(t.state):filter==='running'?['queued','running','waiting_resources','cancel_requested'].includes(t.state):true);return taskList13(taskFilter13(tasks,{...state.taskFilter13,archived:params.get('archive')==='true'}),state.tasks.length?'No matching tasks.':'No tasks yet.',{emptyAction:!state.tasks.length,sort:state.taskSort13,selected:route().startsWith('task/')?route().slice(5):null});}
function taskLabel(value) { return status13(value); }
function applyTask(value) {
  state.taskViews.set(value.task.id, value);
  const index = state.tasks.findIndex(t => t.id === value.task.id);
  if (index < 0) state.tasks.push(value.task); else state.tasks[index] = {...state.tasks[index],...value.task};
}
function observeTask(owner) { taskPoll = { owner, remaining: 60, next: Date.now() + 500, delay: 500, busy: false }; }
async function pollTask() {
  const poll = taskPoll;
  if (!poll || poll.busy || !ownsNavigation(poll.owner) || !route().startsWith("task/") || Date.now() < poll.next || document.visibilityState !== "visible") return;
  const id = route().slice(5), view = state.taskViews.get(id);
  if (!poll.remaining || ["succeeded", "failed", "cancelled", "needs_review"].includes(view?.task.state)) { taskPoll = null; return; }
  poll.busy = true; poll.remaining--;
  try {
    const value = await client.call(`/tasks/${id}`);
    if (taskPoll !== poll || !ownsNavigation(poll.owner)) return;
    const changed = value.task.revision !== view?.task.revision || value.execution.reason !== view?.execution.reason;
    applyTask(value); if (changed) render();
  } catch (err) {
    // Current-session auth loss is global; other error effects belong to this exact poll.
    if (transportAuthFailure(err, poll.owner) || taskPoll !== poll || !ownsNavigation(poll.owner)) return;
    taskPoll = null; showError(err);
  }
  finally { poll.busy = false; poll.delay = Math.min(5000, poll.delay * 1.5); poll.next = Date.now() + poll.delay; }
}
async function taskAction(action) {
  if(state.targetRead13 || state.routeError) return;
  if (!route().startsWith("task/")) return;
  const owner = resultOwner(), id = route().slice(5), view = state.taskViews.get(id);
  if (taskBusy(id) || !view?.execution.allowed_actions.includes(action)) return;
  taskCommands.set(id, owner); taskPoll = null; render();
  const body = action === "reconcile" ? {} : ["cancel","resume"].includes(action) ? { expected_revision: view.task.revision } : { expected_revision: view.task.revision, capability_version: 1, profile_digest: view.execution.profile_digest, ...(action === "retry" ? { previous_attempt_id: view.execution.attempt_id } : {}) };
  try {
    const value = await client.call(`/tasks/${id}/${action}`, { method: "POST", body });
    if (!ownsNavigation(owner)) return;
    applyTask(value); state.message = ""; observeTask(owner);
  } catch (err) { if (transportAuthFailure(err, owner) || !ownsNavigation(owner)) return; showError(err); }
  finally {
    finishTaskCommand13(id, owner);
  }
}
async function saveDraft() {
  if (state.busySave || state.targetRead13 || route()!==state.editorRoute || !(route()==="new"||route().startsWith("draft/"))) return;
  if(supports08()&&state.edit.plan==='deterministic'&&!(state.edit.input_refs||[]).length){try{parseNumbers(state.edit.text);}catch(error){state.message=error.message;render();return;}}
  const owner = { ...resultOwner(), draftId: state.saved?.draft.id || null }, seq = state.seq, focusStarted = document.activeElement?.id;
  if (!owner.session) return;
  activeSave = owner;
  state.busySave = true; state.message = ""; render();
  const value = supports08()?{id:owner.draftId||operationKey(),expected_revision:state.saved?.draft.revision||0,text:state.edit.text,route:state.edit.plan||'rules',context_options:state.edit.model_ref?{model_ref:state.edit.model_ref}:{},input_refs:[...(state.edit.input_refs||[])],lineage:state.edit.lineage||null}:{ id: owner.draftId || operationKey(), expected_revision: state.saved?.draft.revision || 0, text: state.edit.text, core_version_id: state.edit.plan || null };
  try {
    const result = await client.call(supports08()?"/task-drafts":"/drafts", { method: "POST", body: value });
    if (!ownsSave(owner)) return;
    state.saved = result;
    if (seq === state.seq) { state.dirty = false; state.formDrafts = {}; state.buffers.delete(client.session.installation_id); state.buffer = null; state.conflict = null; }
    await load(() => ownsSave(owner));
  } catch (err) {
    if (transportAuthFailure(err, owner) || !ownsSave(owner)) return;
    if (err.code === "revision_conflict" && owner.draftId) {
      try {
        const conflict = await client.call(`/drafts/${owner.draftId}`);
        if (!ownsSave(owner)) return;
        state.conflict = conflict; state.saved = conflict;
      } catch (recoveryError) {
        if (transportAuthFailure(recoveryError, owner) || !ownsSave(owner)) return;
        state.dirty = true; showError(recoveryError); return;
      }
      state.dirty = true;
    }
    showError(err);
  } finally {
    if (ownsSave(owner)) {
      retireSave(); render();
      if (focusStarted === "save-draft" && document.activeElement === document.body) document.getElementById("save-draft")?.focus({ preventScroll: true });
    }
  }
}
async function operationAction(action) {
  if (state.busyOp) return;
  if (state.correlation && state.correlation.installation_id !== client.session?.installation_id) {
    state.correlation = null; state.operation = null; storeMeta(null); state.message = messages.identity_mismatch; render(); return;
  }
  const owner=resultOwner(),operationOwner={};state.operationOwner13=operationOwner;
  const current=()=>state.operationOwner13===operationOwner&&ownsNavigation(owner);
  state.busyOp = true; state.message = "";
  try {
    let c = state.correlation, result;
    if (action === "queue") {
      if (state.targetRead13 || route()!==state.editorRoute) return;
      if (state.dirty || !state.saved?.summary || c) return;
      const s = state.saved;
      c = { installation_id: client.session.installation_id, key: operationKey(), digest: s.request_digest, draft_id: s.draft.id, draft_revision: s.draft.revision };
      state.correlation = c; storeMeta(c);
      result = await client.call(s.launch?"/task-intents":"/intents", { method: "POST", body: { request_key: c.key, request_digest: c.digest, draft_id: c.draft_id, draft_revision: c.draft_revision, core_version_id: s.summary.context.object_version_ids[0], summary_digest: s.summary.summary_digest } });
      if (!current()) return;
      applyOperation(result, c);
      if (result.outcome.status === "pending" && state.correlation?.key === c.key) result = await client.call(`/operations/${c.key}/admit`, { method: "POST", body: { digest: c.digest } });
    } else {
      if (!c) return;
      result = action === "lookup" ? await client.call(`/operations/${c.key}?digest=${encodeURIComponent(c.digest)}`) : await client.call(`/operations/${c.key}/${action === "close-intent" ? "close" : "admit"}`, { method: "POST", body: { digest: c.digest } });
    }
    if (!current()) return;
    applyOperation(result, c);
    await load(current);
    if (current() && result.outcome.status === "accepted" && result.settled) location.hash = `task/${result.outcome.task_id}`;
  } catch (err) { if (current()) showError(err); }
  finally {
    if (state.operationOwner13 === operationOwner) {
      state.operationOwner13 = null; state.busyOp = false;
      // busyOp belongs to this session, not to a retired route. Refresh only
      // current state; all response application and navigation stay fenced.
      if (ownsSession(owner) && state.ready) render();
    }
  }
}
app.addEventListener('keydown',ev=>{
  if(route()==='overview'&&homeActions.keydown(ev))return;
  if(ev.target.closest?.('[role=tablist][aria-label="Agent tools"]')&&['ArrowLeft','ArrowRight','Home','End'].includes(ev.key)){ev.preventDefault();const task=ev.key==='End'||ev.key==='ArrowRight';agentScreen.toolsTab=task?'tasks':'functions';render();document.getElementById(task?'agent-task-tab':'agent-functions-tab')?.focus();return;}
  if(processScreen.handles(route())&&processScreen.keydown?.(ev))return;
  if(taskWorkspace.keydown(ev))return;
  if(chatScreen.keydown(ev))return;
  if(!state.resourceEditor?.confirm||route()!=='resources')return;
  const modal=app.querySelector('.personal-dialog');if(!modal)return;
  if(ev.key==='Escape'){ev.preventDefault();state.resourceEditor.confirm=null;render();document.getElementById('memory-cap')?.focus();return;}
  if(ev.key==='Tab'){const controls=[...modal.querySelectorAll('button:not(:disabled)')];if(!controls.length)return;const index=controls.indexOf(document.activeElement);if(ev.shiftKey&&index<=0){ev.preventDefault();controls.at(-1).focus();}else if(!ev.shiftKey&&(index<0||index===controls.length-1)){ev.preventDefault();controls[0].focus();}}
});
app.addEventListener('focusout',ev=>{
  if(!ev.target.matches?.('input[data-numeric-argument]'))return;
  const value=decimalText(ev.target.value);
  if(value!==ev.target.value){ev.target.value=value;ev.target.dispatchEvent(new Event('input',{bubbles:true}));}
});
app.addEventListener('paste',ev=>{if(taskWorkspace.presets.paste(ev))return;if(!schedule10.native.pasteString(ev))pythonScreen.pasteString(ev);});
// An edit touching the generated address turns it into ordinary text,
// even when its replacement happens to have exactly the same letters.
app.addEventListener('beforeinput',ev=>{
 const field=ev.target,prefix=chatScreen.editPrefix;
 if(field.id==='chat-message'&&prefix&&field.selectionStart<prefix.length){
  chatScreen.editPrefix=null;
  chatScreen.editStep=null;
 }
});
app.addEventListener("input", ev => {
  if(network.input(ev.target))return;
  if(processScreen.handles(route())&&processScreen.update(ev.target))return;
  if(speechDefaults.input(ev.target))return;
  if(route()==='overview'&&homeActions.input(ev.target))return;
  if(privacyUsage.input(ev.target)||hubScreen.input(ev.target))return;
  if(ev.target.id==='workload-select'){const selected=ev.target.value;state.resources.workload_profiles.active=selected;render();return;}
  if(schedule10.native.input(ev.target))return;
  if(ev.target.closest?.('.solve-panel')&&chatScreen.taskCode.input(ev.target))return;
  if(experience.input(ev.target)||codeChoices.input(ev.target)||taskWorkspace.input(ev.target))return;
  if(ev.target.id==='desktop-autostart'){client.call('/desktop/autostart',{method:'POST',body:{enabled:ev.target.checked}}).then(d=>{state.desktop=d;render();}).catch(showError);return;}

  if(chatScreen.input(ev.target))return;
  if(approvedTools.input(ev.target))return;
  if(nativeModels.input(ev.target))return;
  if(agentScreen.input(ev.target))return;
if(route()==='sandbox'&&sandboxScreen.input(ev.target))return;  if(pythonScreen.input(ev.target))return;
  if(ev.target.dataset?.resourcePreset){const editor=state.resourceEditor,r=state.resources;if(!editor||editor.pending||editor.command)return;const preset=ev.target.dataset.resourcePreset,limits=r.resource_presets?.[preset];if(!limits)return;editor.values=resourceValues(limits);editor.preset=preset;editor.seq++;editor.dirty=true;editor.confirm=null;render();return;}

  if(route()==='overview' && homeWorkspace.input(ev.target))return;
  if(ev.target.id==='fleet-text112'){state.edit={...state.edit,text:ev.target.value};state.seq++;state.dirty=true;fleet112.fileName='';fleet112.retire();rememberBuffer();return;}
  if(fleet112.input(ev.target)){render();return;}
  if(['task-search13','task-state13'].includes(ev.target.id)){
    state.taskFilter13=state.taskFilter13||{search:'',status:'all'};
    state.taskFilter13[ev.target.id==='task-search13'?'search':'status']=ev.target.value;const results=document.getElementById('task-results13');if(results)results.innerHTML=filteredTaskCards13();return;
  }
  if(mcp14.input(ev.target))return;
  if(solutions12.input(ev.target))return;
  if(ev.target.dataset.input10){schedule10.remember(ev.target.dataset.input10,ev.target.type==="checkbox"?ev.target.checked:ev.target.value,ev.target.dataset.scope10);return;}
  if(ev.target.dataset.question10){schedule10.remember("text",ev.target.value,ev.target.dataset.question10);return;}
  if(route()==="rules"){context09.input(ev.target);return;}
  if(ev.target.id==='task-file')return;
  if(ev.target.id==='task-answer-text') {const view=state.taskViews.get(route().slice(5));if(view)answerBuffers08.set(questionKey08(view),ev.target.value);return;}
  if (models.input(ev.target)) return;
  if (ev.target.matches("[data-hr-field],[data-hr-mode]")) { hardResources.input(ev.target); return; }
  if (ev.target.closest("#resource-policy")) { resourceInput(); return; }
  if (!ev.target.closest("#local-composer") || state.targetRead13 || route()!==state.editorRoute) return;
  state.edit = { ...state.edit,text: document.getElementById("request-text").value, plan: document.getElementById("plan").value,model_ref:(()=>{const value=document.getElementById('task-model09')?.value;return value?JSON.parse(value):null;})() };
  const attachment = document.getElementById('task-file');
  if (attachment) attachment.disabled = Boolean(state.uploading) || state.edit.plan === 'answer';
  if(ev.target.id==='plan'){state.formDrafts={};state.seq++;state.dirty=true;rememberBuffer();render();return;}
  state.seq += 1; state.dirty = true; rememberBuffer(); captureFormDraft(state, document.getElementById("local-composer"));
  document.getElementById("save-status").textContent = "Unsaved changes";
  const button = app.querySelector('[data-action="queue"]'); if (button) button.disabled = true;
});
app.addEventListener('change',async ev=>{
 if(ev.target.id==='interface-language'){await languages.save({select:ev.target.value});return;}
 if(ev.target.id==='interface-pack'){syncFilePickers(app);await languages.preview(ev.target.files?.[0]);return;}
 if(processScreen.handles(route())){if(ev.target.matches?.('[data-run-file]')){await processScreen.runFile(ev.target.dataset.runFile,ev.target.files?.[0]);return;}if(ev.target.matches?.('[data-process-files]')){await processScreen.files(Array.from(ev.target.files||[]));return;}if(processScreen.update(ev.target))return;}
  if(speechDefaults.input(ev.target))return;
  if(ev.target.type==='file')syncFilePickers(app);
  if(ev.target.tagName==='SELECT')syncControlGeometry(app);
  if(ev.target.id==='hub-manifest-file'){await hubScreen.file(ev.target.files?.[0]);return;}
  if(privacyUsage.input(ev.target)||hubScreen.input(ev.target))return;
  if(ev.target.type==='file')ev.target.title=[...ev.target.files||[]].map(f=>f.name).join(', ');
  if(ev.target.dataset.nativeScheduleMedia){try{await schedule10.native.attach(ev.target.dataset.nativeScheduleMedia,ev.target.files);}catch(err){state.message=err.publicMessage||'Could not attach the selected files.';render();}return;}
  if(ev.target.id==='agent-media'){await pythonScreen.attachAgent(ev.target.files);return;}
  if(ev.target.dataset.functionMedia){await pythonScreen.attachFunction(ev.target.dataset.functionMedia,ev.target.files);return;}
  if(ev.target.id==='chat-attachment'){const files=[...ev.target.files||[]];await chatScreen.attachBatch(files);if(ev.target.isConnected)ev.target.value='';return;}
  if(ev.target.dataset.spBinding){await taskWorkspace.presets.binding(ev.target);return;}
  if(await taskWorkspace.change(ev.target))return;
  if(ev.target.id==='model-import-file'){await (taskWorkspace.handles(route())?taskWorkspace.imports:nativeModels.imports).upload(ev.target.files?.[0]);return;}
  if(ev.target.id==='python-upload'){await pythonScreen.upload(ev.target);return;}
  if(ev.target.id==='fleet-mode112'){await fleet112.chooseMode(ev.target.value);return;}
  if(ev.target.id==='fleet-connection112'){await fleet112.selectConnection(ev.target.value);return;}
  if(ev.target.id==='fleet-file112'){
    const file=ev.target.files?.[0];if(!file)return;const owner=resultOwner(),seq=state.seq,fleetGeneration=fleet112.generation,fleetContext=fleet112.context(),token={};fleet112.readingFile=token;
    const current=()=>fleet112.readingFile===token&&ownsNavigation(owner)&&state.seq===seq&&fleet112.generation===fleetGeneration&&fleet112.context()===fleetContext&&fleet112.isRemote();render();
    try{if(file.size>4096)throw new LocalError('fleet_input_too_large',413);const raw=await file.arrayBuffer();if(raw.byteLength>4096)throw new LocalError('fleet_input_too_large',413);const text=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(raw);if(!current())return;state.edit={...state.edit,text};state.seq++;state.dirty=true;fleet112.retire();fleet112.fileName=file.name;rememberBuffer();render();}
    catch(err){if(!current())return;fleet112.error=err.code||'fleet_input_pin_mismatch';render();}
    finally{if(fleet112.readingFile===token){fleet112.readingFile=null;if(ownsSession(owner)&&state.ready)render();}}return;
  }
  if(ev.target.id!=='task-file'||!supports08())return;
  const owner=resultOwner(),seq=state.seq,file=ev.target.files?.[0];if(!file)return;
  state.uploading=owner;render();
  try {
    if(file.size>4096)throw new LocalError('input_too_large',413);
    const bytes=new Uint8Array(await file.arrayBuffer());
    const result=await client.call('/task-attachments',{method:'POST',body:{name:file.name,content_base64:btoa(String.fromCharCode(...bytes))}});
    if(!ownsEditor(owner)||state.seq!==seq)return;
    state.edit={...state.edit,input_refs:[result.artifact]};state.seq++;state.dirty=true;rememberBuffer();
  } catch(err){if(transportAuthFailure(err,owner)||!ownsEditor(owner))return;showError(err);}
  finally{if(state.uploading===owner){state.uploading=null;if(ownsEditor(owner))render();}}
});

async function extraTask08(action) {
  if(state.targetRead13 || state.routeError) return;
  const owner=resultOwner(),id=route().slice(5),view=state.taskViews.get(id);
  if(!view||taskBusy(id)||!route().startsWith('task/'))return;
  taskCommands.set(id,owner);
  try {
    if(action==='archive-task13') {
      await client.call(`/tasks/${id}/archive`,{method:'POST',body:{archived:!view.archive.archived,expected_revision:view.archive.revision}});
      if(!ownsNavigation(owner))return;const saved=await client.call(`/tasks/${id}`);if(!ownsNavigation(owner))return;applyTask(saved);
    } else if(action==='answer-task08') {
      const q=view.execution.question;if(!q)return;
      const text=answerBuffers08.get(questionKey08(view))||'';if(!text.trim())return;
      const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(text));const hash=Array.from(new Uint8Array(bytes),x=>x.toString(16).padStart(2,'0')).join('');
      const metaKey='splime.task08.answer.v1';let old=null;try{old=JSON.parse(sessionStorage.getItem(metaKey));}catch{}
      const identity=questionKey08(view);if(old?.identity===identity && old.digest!==hash)throw new LocalError('pending_answer_changed',409);
      const meta=old?.identity===identity?old:{identity,digest:hash,key:operationKey()};sessionStorage.setItem(metaKey,JSON.stringify(meta));
      const result=await client.call(`/tasks/${id}/answer`,{method:'POST',body:{expected_revision:view.task.revision,question_id:q.id,question_revision:q.revision,operation_key:meta.key,text}});
      if(!ownsNavigation(owner))return;applyTask(result);answerBuffers08.delete(identity);sessionStorage.removeItem(metaKey);observeTask(owner);
    } else if(action==='lineage-task08') {
      const saved=await client.call(`/tasks/${id}/new-draft`,{method:'POST',body:{}});
      if(!ownsNavigation(owner))return;blankEditor(saved);state.editorRoute=`draft/${saved.draft.id}`;location.hash=state.editorRoute;
    } else if(action==='compact-task09') {
      const compact=await client.call(`/tasks/${id}/tool-view`);if(!ownsNavigation(owner))return;toolViews09.set(id,compact);
    } else if(action==='download-task08') {
      const result=await client.call(`/tasks/${id}/result-file`);if(!ownsNavigation(owner))return;
      const raw=Uint8Array.from(atob(result.content_base64),x=>x.charCodeAt(0));const url=URL.createObjectURL(new Blob([raw],{type:result.media_type}));const a=document.createElement('a');a.href=url;a.download=result.name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
    }
  } catch(err){if(transportAuthFailure(err,owner)||!ownsNavigation(owner))return;showError(err);}
  finally { finishTaskCommand13(id, owner); }
}
app.addEventListener("submit", async ev => {
  if(['chat-create','chat-send'].includes(ev.target.id)){ev.preventDefault();await chatScreen.submit(ev.target);return;}
  if(ev.target.id==='setup-server'){ev.preventDefault();await experience.server(ev.target,ev.submitter?.value==='connect');return;}
  if(ev.target.id==='remote-provider'){ev.preventDefault();await experience.saveProvider(ev.target);return;}

  if(ev.target.id==='native-model-import-preview'){ev.preventDefault();await (taskWorkspace.handles(route())?taskWorkspace.imports:nativeModels.imports).preview();return;}
  if(ev.target.id==='native-model-import-create'){ev.preventDefault();const screen=taskWorkspace.handles(route())?taskWorkspace:nativeModels;await screen.imports.create();screen.schedule();return;}
  if(ev.target.id==="native-model-generate"){ev.preventDefault();await nativeModels.action("generate");return;}
  if(ev.target.id==='registry-mcp-create'||ev.target.id==='model-api-create'){ev.preventDefault();await approvedTools.create(ev.target);return;}
  if(ev.target.id==="agent-answer"){ev.preventDefault();await agentScreen.answer(ev.target);return;}
  if(ev.target.id==="agent-save"){ev.preventDefault();await agentScreen.save(ev.target);return;}
  if(["python-save","python-run"].includes(ev.target.id)){ev.preventDefault();await pythonScreen.action(ev.target.id==="python-save"?"save":"run");return;}
  if(ev.target.id==='home-run'){ev.preventDefault();await homeWorkspace.run();return;}
  ev.preventDefault();
  if(ev.target.id==='fleet-compose112'){if(ev.target.dataset?.fleetUiGeneration!==String(fleet112.generation))return;await fleet112.prepare();return;}
  if(ev.target.id==="native-schedule-form"){await schedule10.action("native-save10",ev.target);return;}
  if(ev.target.id==="schedule-form10"){await schedule10.action("schedule-save10",ev.target);return;}
  if(ev.target.id==='workload-profile'){
    try{const fields=Object.fromEntries(new FormData(ev.target)),name=fields.profile_name;delete fields.profile_name;const limits=Object.fromEntries(Object.entries(fields).map(([k,v])=>[k,Number(v)]));state.resources.workload_profiles=await client.call('/workload-profiles',{method:'PUT',body:{name,limits}});state.resources.workload_profiles.notice='Workload profile saved. Approved versions keep their execution budgets.';state.message='';render();}catch(err){showError(err);}return;
  }
  if (ev.target.id === "resource-policy") { await mutateResource("save"); return; }
  if (ev.target.id === "local-composer") { await saveDraft(); return; }

});
app.addEventListener("click", async ev => {
  if(ev.target.dataset.network){await network.action(ev.target.dataset.network,ev.target.dataset.id);return;}
  if(ev.target.id==='install-language'&&languages.pack){await languages.save({install:languages.pack});return;}
  if(ev.target.id==='retry-languages'){await languages.restore();render();return;}
 const processAction=ev.target.closest?.('[data-process]');if(processAction&&processScreen.handles(route())){ev.preventDefault();await processScreen.action(processAction.dataset.process,processAction.dataset.id);return;}
 const modelChooser=ev.target.closest?.('a[data-model-chooser="studio"]');if(modelChooser&&route().startsWith('studio/')){ev.preventDefault();await taskWorkspace.openModelChooser(modelChooser.getAttribute('href'));return;}
 const usageAction=ev.target.closest?.("[data-usage-action]");if(usageAction){ev.preventDefault();await privacyUsage.action(usageAction.dataset.usageAction);return;}
 const hubAction=ev.target.closest?.("[data-hub-action]");if(hubAction){ev.preventDefault();await hubScreen.perform(hubAction.dataset.hubAction);return;}
 if(ev.target.closest?.('[data-recovery-dismiss]')){await client.call('/experience/recovery/dismiss',{method:'POST',body:{}});experience.recovery=null;render();return;}
 const runtimeAction=ev.target.closest?.('[data-runtime-model-action]');if(runtimeAction){
  ev.preventDefault();if(state.runtimeCommand)return;const profile=runtimeAction.dataset.profile,action=runtimeAction.dataset.runtimeModelAction,owner=resultOwner(),command={profile,action};
  state.runtimeCommand=command;state.runtimeMessage='Waiting for the runtime to confirm END…';render();
  try{const result=await client.call('/local-ai/runtime/'+(action==='force'?'force-stop':'unload'),{method:'POST',body:{profile_id:profile},timeoutMs:30000});
   if(ownsNavigation(owner)&&state.runtimeCommand===command){const target=(result.models||[result]).find(m=>m.profile_id===profile),proven=target?.exit_confirmed&&!(result.task_runs||[]).some(t=>!t.end_confirmed)&&result.setup_end_confirmed!==false;state.runtimeMessage=proven?'Runtime END confirmed.':'Status needs checking. Resources remain reserved until END is confirmed.';}}
  catch(error){if(ownsNavigation(owner)&&state.runtimeCommand===command)state.runtimeMessage=error.publicMessage||'The action is not confirmed. Refresh runtime status before trying again.';}
  finally{if(state.runtimeCommand===command){state.runtimeCommand=null;if(ownsNavigation(owner)&&route()==='resources')await refreshResources(true);}}return;
 }
 if(ev.target.closest?.('[data-runtime-force]')){try{await client.call('/local-ai/runtime/force-stop',{method:'POST',body:{},timeoutMs:30000});await refreshResources(true);}catch(error){showError(error);}return;}
 const retention=ev.target.closest?.('[data-media-retention]');if(retention){ev.preventDefault();const control=document.getElementById('media-retention-days'),days=Number(control.value);control.setCustomValidity(Number.isInteger(days)&&days>=1&&days<=3650?'':'Choose 1–3650 days.');if(!control.reportValidity())return;const media_storage=await client.call('/media/retention',{method:'PUT',body:{days}});state.resources={...state.resources,media_storage};state.mediaCleanup=null;render();return;}
 const clean=ev.target.closest?.('[data-media-clean]');if(clean){ev.preventDefault();if(clean.dataset.mediaClean==='review')state.mediaCleanup=await client.call('/media/cleanup');else if(document.getElementById('media-clean-consent')?.checked){await client.call('/media/cleanup',{method:'POST',body:{consent:true,plan_digest:state.mediaCleanup?.plan_digest}});state.mediaCleanup=null;state.resources=await client.call('/resources');}render();return;}
 const chatTaskStop=ev.target.closest?.('[data-chat-task-stop]');if(chatTaskStop){ev.preventDefault();await chatScreen.attachmentStop(chatTaskStop.dataset.chatTaskStop,chatTaskStop.dataset.chatTaskForce==='true');return;}
 const chatTaskInsert=ev.target.closest?.('[data-chat-task-insert]');if(chatTaskInsert){ev.preventDefault();const row=chatScreen.current.attachment_cards.find(r=>r.id===chatTaskInsert.dataset.chatTaskInsert);chatScreen.stage(row.result.text);return;}
 const chatRemoveMedia=ev.target.closest?.('[data-chat-remove-media]');if(chatRemoveMedia){ev.preventDefault();chatScreen.attachments=chatScreen.attachments.filter(m=>m.media_ref!==chatRemoveMedia.dataset.chatRemoveMedia);render();return;}
 const chatMedia=ev.target.closest?.('[data-chat-media]');if(chatMedia){ev.preventDefault();await chatScreen.attachmentTask(chatMedia.dataset.chatMedia,chatMedia.dataset.task);return;}
 const agentHost=ev.target.closest?.("[data-agent-host]");if(agentHost){ev.preventDefault();await codeChoices.proposalAction(agentHost.dataset.agentHost,agentHost.dataset.id);return;}
 const codeHost=ev.target.closest?.("[data-code-host]");if(codeHost){ev.preventDefault();await (codeHost.closest('.solve-panel')?chatScreen.taskCode:codeChoices).action(codeHost.dataset.codeHost,codeHost.dataset.id);return;}
 const search=ev.target.closest?.("[data-task-search]");if(search){ev.preventDefault();palette.open();return;}
 const homeAction=ev.target.closest?.('[data-home-action]');if(homeAction&&route()==='overview'){ev.preventDefault();await homeActions.action(homeAction.dataset.homeAction,homeAction.dataset.homeId);return;}
 const presetAction=ev.target.closest?.("[data-sp]");if(presetAction){ev.preventDefault();await taskWorkspace.presets.action(presetAction.dataset.sp,presetAction.dataset.id,presetAction);return;}
 const taskAction=ev.target.closest?.("[data-tm]");if(taskAction){ev.preventDefault();await taskWorkspace.action(taskAction.dataset.tm,taskAction.dataset.id);return;}
 const removeFunctionMedia=ev.target.closest?.('[data-function-media-remove]');if(removeFunctionMedia){ev.preventDefault();if(!pythonScreen.busy){const b=pythonScreen.buffer(),name=removeFunctionMedia.dataset.functionMediaRemove;delete b.values[name];delete b.raw[name];delete b.mediaMetadata?.[name];b.operation=null;render();}return;}
 const setupAction=ev.target.closest?.('[data-setup]');if(setupAction){ev.preventDefault();await experience.action(setupAction.dataset.setup);return;}
 const leaveSetup=ev.target.closest?.('[data-setup-leave]');if(leaveSetup){ev.preventDefault();await experience.action('close');location.hash='models';return;}
 const speechAction=ev.target.closest?.('[data-speech-defaults-action]');if(speechAction){ev.preventDefault();await speechDefaults.action(speechAction.dataset.speechDefaultsAction);return;}
 const chatAction=ev.target.closest?.('[data-chat]');if(chatAction){ev.preventDefault();await chatScreen.action(chatAction.dataset.chat,chatAction.dataset.id,chatAction);return;}
 const providerAction=ev.target.closest?.('[data-chat-provider]');if(providerAction){ev.preventDefault();await experience.providerAction(providerAction.dataset.chatProvider,providerAction.dataset.id);return;}
 const desktopAction=ev.target.closest?.('[data-desktop]');if(desktopAction){ev.preventDefault();const owner=resultOwner();if(desktopAction.dataset.desktop==='uninstall'&&(!await ownerDialog({title:'Uninstall desktop launcher?',message:'Remove this Personal launcher and its autostart entry. Saved conversations and the Personal home remain on disk.',action:'Uninstall launcher',destructive:true})||!ownsNavigation(owner)))return;try{state.desktop=await client.call('/desktop/'+desktopAction.dataset.desktop,{method:'POST',body:{}});render();}catch(error){state.message=error.publicMessage||'Desktop integration could not be changed.';render();}return;}

 const mountAction=ev.target.closest?.('[data-sandbox-mount-add],[data-sandbox-mount-remove]');if(mountAction){ev.preventDefault();if(route()==='sandbox')sandboxScreen.input(mountAction);else if(!agentScreen.input(mountAction))pythonScreen.input(mountAction);return;}
 if(ev.target.closest?.('[data-import-file-choose]')){ev.preventDefault();document.getElementById('model-import-file')?.click();return;}
 if(ev.target.closest?.('[data-python-file]')){ev.preventDefault();document.getElementById('python-upload')?.click();return;}
 const nativeModelAction=ev.target.closest?.("[data-native-model]");if(nativeModelAction){ev.preventDefault();if(taskWorkspace.handles(route())&&taskWorkspace.imports.open){const a=nativeModelAction.dataset.nativeModel;if(a.startsWith('import-')){await taskWorkspace.imports.action(a.slice(7),nativeModelAction.dataset.nativeModelId);taskWorkspace.schedule();return;}if(a==='select'){await taskWorkspace.action('open-imported',nativeModelAction.dataset.nativeModelId);return;}}await nativeModels.action(nativeModelAction.dataset.nativeModel,nativeModelAction.dataset.nativeModelId);return;}
 const registryAction=ev.target.closest?.('[data-registry-mcp]');if(registryAction){ev.preventDefault();await approvedTools.action(registryAction.dataset.registryMcp,registryAction.dataset.id);return;}
 const questionOption=ev.target.closest?.("[data-question-option]");if(questionOption){ev.preventDefault();agentScreen.chooseAnswer(Number(questionOption.dataset.questionOption));document.getElementById("agent-answer-text")?.focus();return;}
 const agentAction=ev.target.closest?.("[data-agent-action]");if(agentAction){ev.preventDefault();await agentScreen.action(agentAction.dataset.agentAction,agentAction.dataset.id);return;}
 const sandboxAction=ev.target.closest?.("[data-sandbox-action]");if(sandboxAction){ev.preventDefault();await sandboxScreen.action(sandboxAction.dataset.sandboxAction);return;}
 const pythonAction=ev.target.closest?.("[data-python-action]");if(pythonAction){ev.preventDefault();await pythonScreen.action(pythonAction.dataset.pythonAction,pythonAction.dataset.pythonId);return;}
 const sort=ev.target.closest?.('[data-task-sort]');
 if(sort){const key=sort.dataset.taskSort;state.taskSort13={key,direction:state.taskSort13?.key===key?-state.taskSort13.direction:1};render();document.querySelector(`[data-task-sort="${key}"]`)?.focus();return;}
 const modelRow=ev.target.closest?.('[data-model-row]');if(modelRow&&route()==='models'&&!ev.target.closest?.('button,a')){await models.action('select',modelRow.dataset.modelRow);return;}
 const solutionRow=ev.target.closest?.('[data-solution-row]');if(solutionRow&&!ev.target.closest?.('button,a,input,select,textarea')&&window.getSelection?.()?.isCollapsed!==false){location.hash='function/'+solutionRow.dataset.solutionRow;return;}
 const row=ev.target.closest?.('[data-task-row]');
 if(row&&!ev.target.closest?.('a,button,input,select,textarea')&&window.getSelection?.()?.isCollapsed!==false){location.hash=row.dataset.taskHref||'task/'+row.dataset.taskRow;return;}

  const workspaceAction=ev.target.closest('[data-workspace-action]');
  if(workspaceAction){ev.preventDefault();if(workspaceAction.dataset.workspaceAction==='recover')await homeWorkspace.run(true);return;}

  const accessAction=ev.target.closest('[data-model-access]');
  if(accessAction){ev.preventDefault();const owner=resultOwner();await fleetModelAccess.act(fleet112,accessAction,()=>ownsNavigation(owner),render);return;}
  const fleetAction=ev.target.closest('[data-fleet-action]');
  if(fleetAction){
    ev.preventDefault();
    const owner=resultOwner(),generation=fleet112.generation,context=fleet112.context(),action=fleetAction.dataset.fleetAction;
    await fleet112.action(action,fleetAction);
    // Fleet redraws preserve their own command focus, without touching a new
    // navigation, namespace, Draft or a focus the user moved during the call.
    if(ownsNavigation(owner)&&generation===fleet112.generation&&context===fleet112.context()&&document.body&&document.activeElement===document.body){
      const target=(action.startsWith('terminal-')?(document.getElementById('terminal115-error')||document.getElementById('terminal115-title')):null)||(action.startsWith('offline-')?document.getElementById('offline114-error'):null)||document.getElementById('fleet-error112')
        ||(/^[a-z-]+$/.test(action)?document.querySelector(`[data-fleet-action="${action}"]:not(:disabled)`):null)
        ||document.querySelector('[data-fleet-action="read"]:not(:disabled)')
        ||document.getElementById('route-title');
      target?.focus({preventScroll:!fleet112.error});
    }
    return;
  }
  const mcpAction=ev.target.closest("[data-mcp-action]");
  if(mcpAction&&route()==="mcp"){await mcp14.action(mcpAction.dataset.mcpAction,mcpAction.dataset.mcpId);return;}
  const solutionAction=ev.target.closest("[data-solution-action]");
  if(solutionAction&&(route()==="solutions"||route().startsWith("solution/"))){await solutions12.action(solutionAction.dataset.solutionAction);return;}
  if (ev.target.closest('a[href="#new"]') && !ev.target.closest('[data-draft-return]') && !ev.defaultPrevented && (ev.button ?? 0) === 0 && !ev.metaKey && !ev.ctrlKey && !ev.shiftKey && !ev.altKey) {
    // An explicit new-task command owns a fresh editor; read-only reconnect
    // and explicit buffer restore keep their existing editor identity.
    rememberBuffer(); blankEditor(); state.editorRoute = "new"; state.resume = null; state.message = "";
    if (route() === "new") render();
    return;
  }
  const contextTarget=ev.target.closest("[data-context-action]");
  if(contextTarget&&route()==="rules"){try{await context09.action(contextTarget.dataset.contextAction,contextTarget.dataset.contextId,contextTarget.dataset.contextRevision);}catch(err){showError(err);}return;}
  const modelTarget = ev.target.closest("[data-model-action]");
  if (modelTarget && route() === "models") { await models.action(modelTarget.dataset.modelAction, modelTarget.dataset.modelId); return; }
  const target = ev.target.closest("[data-action]"); if (!target) return;
  const action = target.dataset.action;
  if(action==='sidebar-toggle'){sidebarCollapsed=!sidebarCollapsed;render();document.querySelector('[data-action="sidebar-toggle"]')?.focus();return;}
  try {
    if(action==='native-profile'){
      const owner=resultOwner(),profile=state.caps.capabilities.execution_profile09;
      if(!nativeProfileCommand)nativeProfileCommand={session:client.session,body:{schema_version:1,operation_id:operationKey(),expected_revision:profile.revision,mode:'native_admission_monitoring',decision_ref:'Console owner explicit native09 selection'}};
      const cmd=nativeProfileCommand;if(cmd.session!==client.session)return;
      try{await client.call('/execution-profile',{method:'POST',body:cmd.body});if(!ownsNavigation(owner)||nativeProfileCommand!==cmd)return;nativeProfileCommand=null;await load(()=>ownsNavigation(owner));await navigate();}
      catch(err){if(!ownsNavigation(owner))return;state.message=`Selection unconfirmed: ${err.code}. Check again using the same request.`;render();}return;
    }
    if(action==='schedule-from-task10'){const owner=resultOwner(),id=route().slice(5),t=state.taskViews.get(id)?.task;const template=await client.call(`/tasks/${id}/schedule-template`,{method:'POST',body:{}});if(!ownsNavigation(owner))return;const b=schedule10.buffer('schedule-compose');b.text=JSON.stringify({text:t.original_request,input_refs:t.inputs,template});b.dirty=true;location.hash='schedules';return;}
    if(action.endsWith("10") && (route()==="schedules"||route()==="inbox"||route().startsWith("schedule/"))){await schedule10.action(action,ev.target.closest("[data-action]"));return;}
    if(action==='edit-solution-inputs'){await homeWorkspace.editTask(state.taskViews.get(route().slice(5)));return;}
    if(['archive-task13','answer-task08','lineage-task08','download-task08','compact-task09'].includes(action)){await extraTask08(action);return;}
    if(action==='remove-task-file'){state.edit={...state.edit,input_refs:[]};state.seq++;state.dirty=true;rememberBuffer();render();return;}
    if (action.startsWith("hr-")) { await hardResources.action(action.slice(3)); return; }
    if(action==='res-dismiss-confirm'){state.resourceEditor.confirm=null;render();document.getElementById('memory-cap')?.focus();return;}
    if (action.startsWith("res-")) { if (action === "res-refresh") { state.resourceTicks = 60; await refreshResources(true); } else await mutateResource(action.slice(4)); return; }
    if (action.startsWith("task-")) { await taskAction(action.slice(5)); return; }
    if (["queue", "lookup", "close-intent", "resume-admit"].includes(action)) { await operationAction(action); return; }
    if (action === "theme") { const theme=document.documentElement.dataset.theme === "light" ? "dark" : "light";document.documentElement.dataset.theme=theme;try{await client.call('/experience/preferences',{method:'POST',body:{theme}});}catch(error){if(client.isSessionLoss(error))throw error;state.message='The theme changed for this page, but its saved preference could not be confirmed. Try again before reloading.';render();}return; }
    if (action === "restore-buffer") {
      if (state.buffer?.installation_id !== client.session?.installation_id) return;
      blankEditor(state.buffer.saved); state.edit = { ...state.buffer.edit }; state.dirty = true; state.seq += 1; state.formDrafts = {}; state.editorRoute = "new";
      if (route() !== "new") location.hash = "new"; else render(); return;
    }
    if(action==='overview-refresh'){overview13.remaining=3;await overview13.refresh();return;}

    if (action === "rotate") { if (state.authBusy) return; const authToken=beginAuthAction(); try { rememberBuffer(); await client.rotate(); fleet112.clearSession();models.retire(); await load(); await navigate(); } finally { endAuthAction(authToken); } return; }
    if (action === "reconnect") { if (!client.session) await client.probe(); await load(); state.message = ""; await navigate(); }
  } catch (err) { showError(err); }
});
window.addEventListener("hashchange", async () => {
 try{await navigate();}catch(error){showError(error);}
});
window.addEventListener("beforeunload", ev => { if (state.dirty || state.buffers.size || fleet112.preparing || [...resourceBuffers.values()].some(v => v.dirty || v.pending)) { ev.preventDefault(); ev.returnValue = ""; } });
setInterval(() => { pollTask().catch(showError); }, 500);
setInterval(() => { if (client.session && state.ready && route() === "resources" && document.visibilityState === "visible" && state.resourceTicks > 0) { state.resourceTicks--; refreshResources(false); } }, 2000);
// Bounded observation only: no automatic admission, key issuance or model wake.
setInterval(() => { if (client.session && document.visibilityState === "visible") client.call("/session").catch(showError); }, 15000);
async function recoverSession(){
 if(state.authBusy)return;
 const token=beginAuthAction();
 try{await client.probe();state.message='';await load();await navigate();}
 finally{endAuthAction(token);}
}
try { await recoverSession(); } catch (err) { showError(err); }

setInterval(() => { if (client.session && state.ready && route() === "resources" && document.visibilityState === "visible") { const info = document.getElementById("resource-info"); if (info) info.innerHTML = resourceInfo(); } }, 1000);

setInterval(() => { if (client.session && state.ready && route() === "models" && document.visibilityState === "visible" && models.ticks > 0) { models.ticks--; models.refresh(); } }, 2000);

setInterval(()=>{if(client.session&&state.ready&&route()==="overview"&&document.visibilityState==="visible")overview13.tick().catch(showError);},1000);

// Skip navigation focuses the current page without changing its entity route.
document.addEventListener?.('click',ev=>{if(ev.target.closest?.('a.skip-link')){ev.preventDefault();document.getElementById('route-title')?.focus({preventScroll:true});}});

setInterval(()=>{if(client.session&&state.ready&&document.visibilityState==="visible")fleet112.tick().catch(showError);},1000);

document.addEventListener?.('keydown',ev=>{if(['Tab','Enter','ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(ev.key)&&document.documentElement?.dataset)document.documentElement.dataset.input='keyboard';});
document.addEventListener?.('pointerdown',()=>{if(document.documentElement?.dataset)document.documentElement.dataset.input='pointer';});

function desktopSettings(){const d=state.desktop;return `<section class="local-card"><h2>${ui('Desktop launcher')}</h2><p>${ui(d?.installed?'Installed for this Personal home.':'Open this Personal home from an icon.')}</p><button class="button secondary" data-desktop="${d?.installed?'uninstall':'install'}">${ui(d?.installed?'Uninstall launcher':'Install desktop launcher')}</button>${d?.installed?`<label class="personal-check"><input type="checkbox" id="desktop-autostart" ${d.autostart?'checked':''}>${ui('Start splime at login (optional)')}</label>`:''}</section>`;}
app.addEventListener('change',async ev=>{if(ev.target.id==='desktop-autostart'){try{state.desktop=await client.call('/desktop/autostart',{method:'POST',body:{enabled:ev.target.checked}});render();}catch(error){state.message=error.publicMessage||'Autostart could not be changed.';render();}}});

document.addEventListener('keydown',ev=>{
 if(ev.defaultPrevented)return;
 if(!experience.open)return;
 const dialog=document.querySelector('.personal-wizard');if(!dialog)return;
 if(ev.key==='Escape'){ev.preventDefault();experience.action('close');return;}
 if(ev.key==='Tab'){const nodes=[...dialog.querySelectorAll('a[href],button:not([disabled]),input:not([disabled]),textarea:not([disabled]),select:not([disabled]),summary')].filter(el=>el.getClientRects().length);const first=nodes[0],last=nodes.at(-1);if(ev.shiftKey&&(!dialog.contains(document.activeElement)||document.activeElement===first)){ev.preventDefault();last?.focus();}else if(!ev.shiftKey&&(!dialog.contains(document.activeElement)||document.activeElement===last)){ev.preventDefault();first?.focus();}}
});

document.addEventListener('visibilitychange',()=>{acknowledgeTab();if(chatScreen.handles(route())&&client.session)chatScreen.schedule();});

document.addEventListener('visibilitychange',()=>{if(client.session&&taskWorkspace.handles(route()))taskWorkspace.schedule();});

document.addEventListener('visibilitychange',()=>{if(client.session&&pythonScreen.handles(route()))pythonScreen.poll(route(),pythonScreen.h.owner());});

document.addEventListener('visibilitychange',()=>{if(client.session&&processScreen.handles(route()))processScreen.schedule();});
