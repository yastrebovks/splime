"""The base distribution must retain the formats used by packaged contracts."""
from pathlib import Path
import tomllib
from packaging.requirements import Requirement
from jsonschema import Draft202012Validator, FormatChecker


def test_calendar_format_support_is_a_runtime_dependency_not_a_dev_extra():
    root=Path(__file__).parents[2]
    project=tomllib.loads((root/'pyproject.toml').read_text())['project']
    names={Requirement(item).name for item in project['dependencies']}
    # jsonschema skips date-time checks when its optional RFC3339 validator is
    # absent. Our closed contracts rely on that check in a base wheel install.
    assert 'rfc3339-validator' in names
    checker=FormatChecker()
    for format,good,bad in [('date-time','2026-12-06T09:30:00Z','not-a-date'),
                            ('date','2026-12-06','2026-02-30'),
                            ('uuid','8ce199e6-9d6a-4bdb-9890-b3accb194f68','not-an-id')]:
        validator=Draft202012Validator({'type':'string','format':format},format_checker=checker)
        assert validator.is_valid(good)
        assert not validator.is_valid(bad)
