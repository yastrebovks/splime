"""Data-only immutable agent definition; execution belongs to Personal."""

from dataclasses import dataclass
from typing import Any
from spl.core.ir.common import DBase
from spl.core._yaml import yaml


@dataclass(frozen=True)
class DAgent(DBase):
    name: str
    definition: dict[str, Any]


def _represent(dumper, value):
    return dumper.represent_mapping("!DAgent", {"name": value.name, "definition": value.definition})


yaml.add_representer(DAgent, _represent)
