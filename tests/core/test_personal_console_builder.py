import os
import shutil
import pytest
from tools.build_personal_console import collect


def test_finite_esm_graph_uses_parsed_imports_and_allows_provider_url_data(tmp_path):
    node = os.environ.get("SPL_NODE") or shutil.which("node")
    assert node, "Provide the existing build-time Node parser with SPL_NODE."
    (tmp_path / "app.js").write_text("import {value} from './child.js'; export const url='https://provider.example';")
    (tmp_path / "child.js").write_text("export const value=1;")
    assert collect(tmp_path, ["app.js"], node) == ["app.js", "child.js"]
    (tmp_path / "child.js").write_text("export * from 'https://external.example/module.js';")
    with pytest.raises(ValueError, match="Non-relative"):
        collect(tmp_path, ["app.js"], node)
    (tmp_path / "child.js").write_text("import '../outside.js';")
    with pytest.raises(ValueError):
        collect(tmp_path, ["app.js"], node)


def test_subtitle_exports_keep_wire_timecodes_under_process_locale():
    import subprocess
    from pathlib import Path
    import spl.personal

    node = os.environ.get("SPL_NODE") or shutil.which("node")
    assert node, "Provide the existing build-time Node parser with SPL_NODE."
    module = (Path(spl.personal.__file__).parent / "console/local/task-workspace.js").as_uri()
    script = """
      import assert from 'node:assert/strict';
      const {subtitles}=await import(process.argv[1]);
      const result={segments:[{start:3723.456,end:3724.9996,text:'Привет --> world',speaker:'S1'}]};
      assert.equal(subtitles(result),'1\\n01:02:03,456 --> 01:02:05,000\\nS1: Привет → world\\n');
      assert.equal(subtitles(result,true),'WEBVTT\\n\\n1\\n01:02:03.456 --> 01:02:05.000\\nS1: Привет → world\\n');
    """
    subprocess.run([node, "--input-type=module", "--eval", script, module], check=True, capture_output=True, timeout=10)
