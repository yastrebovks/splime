"""One default for command-line and desktop entry points; never migrates data."""

from pathlib import Path


def default_home():
    return Path.home() / "splime-personal"
