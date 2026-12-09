"""Every test runs against a Gojira release cache of its own (a page render
names the releases already fetched onto the machine, and the machine the tests
run on has its own), and none asks the network which release is newest: a test
that wants a newest release hands make_app a `latest` of its own."""

import pytest

from stack import ui as _ui
from stack.clients import ToolError


@pytest.fixture(autouse=True)
def _own_gojira_cache(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("STACK_CACHE", str(tmp_path_factory.mktemp("stack-cache")))
    monkeypatch.setattr(_ui, "latest_gojira_release",
                        lambda: (_ for _ in ()).throw(ToolError("tests never ask the network for Gojira's releases")))
