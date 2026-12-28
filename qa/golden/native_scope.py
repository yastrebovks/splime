"""QA authorization boundary; native gates never dispatch live Docker work.

Read-only engine inventory is not container execution. Mocked Docker unit
tests remain part of the native SDK suite. No production policy is changed.
"""
import json
import os
from pathlib import Path
import re
import runpy
import sys

KNOWN_GOLDENS=set('''gp10_signatures.py
gp11_results.py
gp12_process_errors.py
gp13_registry_functions.py
gp14_registry_mcp.py
gp15_registry_worker.py
gp16_worker_cancel.py
gp17_hardware.py
gp18_model_cache.py
gp19_persistent_model.py
gp1_python.py
gp20_prompt_cache.py
gp21_native_tools.py
gp22_agent_tool.py
gp23_agent_approval.py
gp24_agent_budgets.py
gp25_agent_rights.py
gp26_agent_cancel.py
gp27_agent_mcp.py
gp28_model_switch.py
gp29_tool_injection.py
gp2_function.py
gp30_cli.py
gp31_local_delivery.py
gp32_stage2_a.py
gp33_personal_code_function.py
gp34_resident_models.py
gp35_cross_model_delegation.py
gp36_agent_questions.py
gp37_structured_output.py
gp38_model_qualification.py
gp39_openai_api.py
gp3_error.py
gp40_model_import.py
gp41_docker_sandbox.py
gp42_sandbox_network.py
gp43_model_owner_crash.py
gp44_stage2_1_data.py
gp45_personal_overhead.py
gp47_gpu_metal.py
gp48_cuda_consent.py
gp49_console_worker_connect.py
gp4_dependencies.py
gp50_personal_models.py
gp51_first_run.py
gp52_conversation.py
gp53_remote_conversation.py
gp54_desktop.py
gp55_chat_settings.py
gp56_agent_conversations.py
gp57_setup_errors.py
gp58_ui_polish.py
gp59_composer_focus.py
gp5_cancel.py
gp60_task_models.py
gp61_task_models.py
gp62_task_models.py
gp63_task_models.py
gp64_task_models.py
gp65_task_models.py
gp66_task_models.py
gp67_task_models.py
gp68_task_models.py
gp69_task_models.py
gp6_model.py
gp70_task_models.py
gp71_task_models.py
gp72_task_models.py
gp73_task_models.py
gp74_task_models.py
gp75_task_models.py
gp76_task_api.py
gp77_task_browser.py
gp78_task_models.py
gp79_memory_admission.py
gp7_mcp.py
gp80_chat_fixes.py
gp81_runtime_recovery.py
gp82_fresh_placement.py
gp83_semantic_search.py
gp84_shortlist.py
gp85_function_info.py
gp8_crash.py
gp9_dataframe.py
gp9_sdk.py'''.split())

DOCKER_ONLY={'gp41_docker_sandbox.py','gp42_sandbox_network.py','gp64_task_models.py'}
MIXED={
    'gp66_task_models.py':['docker OCR qualification, PDF and cancellation'],
    'gp67_task_models.py':['docker ASR qualification and active cancellation'],
    'gp82_fresh_placement.py':['reviewed Docker install/load/reply'],
    'gp84_shortlist.py':['Docker Tesseract pages/SDK/recipe','Docker task pairs','Docker GigaAM codecs/Auto setup','Docker PDF error probes'],
}
REASON='Docker execution is outside the selected native-only authorization scope.'
_installed=False
_denials=[]

def docker_enabled():return os.environ.get('SPL_GOLDEN_DOCKER','0')=='1'

def not_run(label):
    value={'scope':label,'status':'NOT_RUN','reason':REASON}
    print(label+' NOT_RUN: '+REASON,flush=True)
    return value

def require_docker(label):
    if not docker_enabled():raise PermissionError(label+': '+REASON)

def placements(number,choices=('host','docker')):
    if docker_enabled():return choices
    if 'docker' in choices:not_run('GP'+str(number)+' Docker portion')
    return tuple(p for p in choices if p!='docker')

def not_run_inventory():
    return ([{'script':name,'reason':REASON} for name in sorted(DOCKER_ONLY)]
        +[{'script':name,'portion':portion,'reason':REASON} for name,parts in MIXED.items() for portion in parts])

def _block(detail):
    _denials.append(detail)
    print('NATIVE_SCOPE_BLOCKED: '+detail,file=sys.stderr,flush=True)
    raise PermissionError(REASON+' '+detail)

def _audit(event,args):
    if docker_enabled():return
    if event in {'os.system','os.exec','os.posix_spawn'}:
        if event=='os.system':
            text=os.fsdecode(args[0])
            if re.search(r'(?:^|[;&|\s])(?:[^\s;&|]*/)?docker(?:-compose)?\s',text):_block('Docker shell execution is not native authorized')
            return
        executable,command=args[:2]
    elif event=='subprocess.Popen':
        executable,command=args[:2]
        if Path(os.fsdecode(executable)).name in {'sh','bash','zsh'}:
            words=list(command) if not isinstance(command,(str,bytes)) else [command]
            if any(re.search(r'(?:^|[;&|\s])(?:[^\s;&|]*/)?docker(?:-compose)?\s',os.fsdecode(v)) for v in words[1:]):_block('Docker shell execution is not native authorized')
        if Path(os.fsdecode(executable)).name not in {'docker','docker.exe','docker-compose'}:return
    else:
        executable=command=None
    if executable is not None:
        if Path(os.fsdecode(executable)).name in {'sh','bash','zsh'}:
            words=list(command) if not isinstance(command,(str,bytes)) else [command]
            if any(re.search(r'(?:^|[;&|\s])(?:[^\s;&|]*/)?docker(?:-compose)?\s',os.fsdecode(v)) for v in words[1:]):_block('Docker shell execution is not native authorized')
        if Path(os.fsdecode(executable)).name not in {'docker','docker.exe','docker-compose'}:return
        words=list(command) if not isinstance(command,(str,bytes)) else os.fsdecode(command).split()
        # Known read-only probes are metadata, never permission to execute.
        words=[os.fsdecode(v) for v in words[1:]]
        while words and words[0].startswith('-'):
            flag=words.pop(0)
            if flag in {'-H','--host','--context','-c','--config'} and words:words.pop(0)
        allowed={'version','info','ps','images','inspect','logs','events','stats','top'}
        if words and words[0] in allowed:return
        if len(words)>1 and words[0] in {'context','image','container','network','volume'} and words[1] in {'inspect','ls','show','list'}:return
        _block('Docker CLI mutation '+(words[0] if words else '<unknown>'))
    if event=='http.client.send':
        connection,data=args
        if type(connection).__module__!='spl.daemon.docker_source':return
        if isinstance(data,(bytes,bytearray)) and re.match(rb'(?:POST|PUT|PATCH|DELETE) /(?:v[0-9.]+/)?(?:containers|images|networks|volumes|exec|build|services|plugins|swarm)(?:[/ ?])',data):
            _block('Docker Engine mutation '+data.split(b'\r\n',1)[0].decode('ascii',errors='replace'))

def install_guard():
    global _installed
    if not _installed:sys.addaudithook(_audit);_installed=True

def pytest_configure(config):install_guard()

def pytest_sessionfinish(session,exitstatus):
    if not docker_enabled() and _denials:session.exitstatus=1

if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='not-run':print(json.dumps(not_run_inventory()))
    elif len(sys.argv)>2 and sys.argv[1]=='run':
        script=sys.argv[2]
        if Path(script).name not in KNOWN_GOLDENS:raise SystemExit('Golden scope inventory does not include '+Path(script).name+'; review authorization before execution.')
        sys.argv=sys.argv[2:];install_guard()
        try:runpy.run_path(script,run_name='__main__')
        finally:
            if not docker_enabled() and _denials:raise SystemExit('Native scope tripwire refused a Docker mutation.')
    else:raise SystemExit('Use native_scope.py run SCRIPT or not-run.')
