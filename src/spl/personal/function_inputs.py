"""One signature/default contract for review and execution, without execution."""

from copy import deepcopy
from jsonschema import Draft202012Validator
from .local_python.service import PythonFailure


def arguments_for(schema, value):
    if not isinstance(value, dict):
        raise PythonFailure("invalid_arguments", 422, "Provide named function arguments.")
    arguments = deepcopy(value)
    for name, spec in schema["properties"].items():
        if name not in arguments and "default" in spec:
            arguments[name] = deepcopy(spec["default"])
        elif name not in arguments and name not in schema["required"]:
            arguments[name] = None
    error = next(Draft202012Validator(schema).iter_errors(arguments), None)
    if error:
        raise PythonFailure(
            "invalid_arguments", 422, "Inputs do not match the function signature: " + error.message[:300]
        )
    return arguments
