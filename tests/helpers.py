import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.config import load_config

from html.parser import HTMLParser


class _Inputs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = {}

    def handle_starttag(self, tag, attrs):
        if tag == "input":
            values = dict(attrs)
            if values.get("name"):
                self.values[values["name"]] = values.get("value", "")


def hidden_inputs(html):
    parser = _Inputs()
    parser.feed(html)
    return parser.values


def mock_config():
    """Use the checked-in defaults even in a configured sandbox checkout."""
    with TemporaryDirectory() as temporary, patch.dict(os.environ, clear=True):
        return load_config(Path(temporary) / "config.toml")
