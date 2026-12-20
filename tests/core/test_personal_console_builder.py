import os,shutil
import pytest
from tools.build_personal_console import collect


def test_finite_esm_graph_uses_parsed_imports_and_allows_provider_url_data(tmp_path):
    node=os.environ.get('SPL_NODE') or shutil.which('node')
    assert node,'Provide the existing build-time Node parser with SPL_NODE.'
    (tmp_path/'app.js').write_text("import {value} from './child.js'; export const url='https://provider.example';")
    (tmp_path/'child.js').write_text('export const value=1;')
    assert collect(tmp_path,['app.js'],node)==['app.js','child.js']
    (tmp_path/'child.js').write_text("export * from 'https://external.example/module.js';")
    with pytest.raises(ValueError,match='Non-relative'):collect(tmp_path,['app.js'],node)
    (tmp_path/'child.js').write_text("import '../outside.js';")
    with pytest.raises(ValueError):collect(tmp_path,['app.js'],node)


def test_subtitle_exports_keep_wire_timecodes_under_process_locale():
    import subprocess
    from pathlib import Path
    import spl.personal
    node=os.environ.get('SPL_NODE') or shutil.which('node')
    assert node,'Provide the existing build-time Node parser with SPL_NODE.'
    module=(Path(spl.personal.__file__).parent/'console/local/task-workspace.js').as_uri()
    script="""
      import assert from 'node:assert/strict';
      const {subtitles}=await import(process.argv[1]);
      const result={segments:[{start:3723.456,end:3724.9996,text:'Привет --> world',speaker:'S1'}]};
      assert.equal(subtitles(result),'1\\n01:02:03,456 --> 01:02:05,000\\nS1: Привет → world\\n');
      assert.equal(subtitles(result,true),'WEBVTT\\n\\n1\\n01:02:03.456 --> 01:02:05.000\\nS1: Привет → world\\n');
    """
    subprocess.run([node,'--input-type=module','--eval',script,module],check=True,capture_output=True,timeout=10)


def test_html_entrypoint_discovers_unlisted_styles_and_modules(tmp_path):
    import json
    from tools.build_personal_console import build
    node=os.environ.get('SPL_NODE') or shutil.which('node')
    assert node,'Provide the existing build-time Node parser with SPL_NODE.'
    (tmp_path/'local').mkdir()
    (tmp_path/'local.html').write_text('<link rel="stylesheet" href="/assets/local/overlays.css"><script src="/appearance.js"></script><script type="module" src="/assets/local/app.js"></script>')
    (tmp_path/'local/overlays.css').write_text('@import "./tokens.css";select{background-image:url("./chevron.svg")} .arrow{marker-end:url("#arrow")}')
    (tmp_path/'local/tokens.css').write_text(':root{--gap:8px}')
    (tmp_path/'local/chevron.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    (tmp_path/'local/app.js').write_text('import "./child.js";')
    (tmp_path/'local/child.js').write_text('export const value=1;')
    (tmp_path/'manifest.json').write_text(json.dumps({'files':{'local.html':'old-seed'}}))
    result=build(tmp_path,node)
    manifest=json.loads((tmp_path/'manifest.json').read_text())
    assert set(manifest['files'])=={'local.html','local/overlays.css','local/tokens.css','local/chevron.svg','local/app.js','local/child.js'}
    assert result['public_files']==6


@pytest.mark.parametrize('reference',['https://external.example/style.css','//external.example/style.css','/unowned-style.css','../outside.css','/assets/../outside.css'])
def test_html_entrypoint_cannot_expand_to_external_or_unowned_resources(tmp_path,reference):
    node=os.environ.get('SPL_NODE') or shutil.which('node')
    assert node,'Provide the existing build-time Node parser with SPL_NODE.'
    (tmp_path/'local.html').write_text('<link rel="stylesheet" href="'+reference+'">')
    with pytest.raises(ValueError):collect(tmp_path,['local.html'],node)


@pytest.mark.parametrize('reference',['https://external.example/icon.svg','//external.example/icon.svg','data:image/svg+xml,blocked','/unowned.svg','../outside.svg','/assets/../outside.svg'])
def test_css_assets_cannot_expand_to_external_or_unowned_resources(tmp_path,reference):
    node=os.environ.get('SPL_NODE') or shutil.which('node')
    assert node,'Provide the existing build-time Node parser with SPL_NODE.'
    (tmp_path/'styles.css').write_text('select{background-image:url("'+reference+'")}')
    with pytest.raises(ValueError):collect(tmp_path,['styles.css'],node)
