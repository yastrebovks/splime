"""Worker bridge for native Function IR, without importing Personal controllers."""

from copy import deepcopy
import linecache
from pathlib import Path
import runpy
import sys
import types


def execute_definition(saved, arguments):
    if saved.get("provenance", "owner") != "owner" or saved.get("trust_mode") == "docker_sandbox":
        raise RuntimeError(
            "Generated/external Function source requires the approved Personal Docker sandbox; generic host worker execution is unavailable."
        )
    if saved.get("model_access"):
        raise RuntimeError(
            "Function model access requires the Personal task-scoped model owner; generic worker execution is unavailable."
        )
    from jsonschema import Draft202012Validator

    supplied = {k: arguments[k] for k in saved["input_schema"]["properties"] if k in arguments}
    for name, spec in saved["input_schema"]["properties"].items():
        if name not in supplied and name not in saved["input_schema"]["required"]:
            supplied[name] = deepcopy(spec.get("default"))
    Draft202012Validator(saved["input_schema"]).validate(supplied)
    # The same stdlib result converter also runs in dependency-only R1 venvs.
    # Load its shipped data/code file without importing spl.personal.__init__.
    convert = runpy.run_path(str(Path(__file__).parent / "personal/local_python/runner.py"))["json_result"]
    module = types.ModuleType("__splime_user__")
    filename = saved["filename"]
    module.__file__ = filename
    sys.modules[module.__name__] = module
    source = saved["source"]
    linecache.cache[filename] = (len(source), None, source.splitlines(True), filename)
    exec(compile(source, filename, "exec"), module.__dict__)
    return convert(getattr(module, saved["entrypoint"])(**supplied))
