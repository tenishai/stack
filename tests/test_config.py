"""`stack config`: an app's config file, written again from its template.

`install` leaves a Secret that exists alone, so a setting changed in a template
reached a running install only when someone edited the Secret by hand. `config`
fills the template again, says which keys differ, and writes them when asked.
"""

import base64

import pytest
import yaml

from stack import clients
from stack.clients import ToolError
from stack.model import Stack
from stack.steps import Clients, Installer, Options
from tests.fakes import FakeGitHub, FakeGojira, FakeKubectl

TEMPLATE = (
    '# the app reads this at start\n'
    'gojira_token: "{gojira_token}"\n'
    'runtime_image: runtime:v2\n'
    'db_url: "<DATABASE_URL>"\n'
    'operators: [a@example.com]\n'
)


def _config(tmp_path, kubectl, *, names=None, write=False):
    (tmp_path / "kobo.tmpl").write_text(TEMPLATE)
    stack = Stack.model_validate({
        "cluster": {"name": "c", "gcp_project": "proj", "location": "us-central1"},
        "apps": [
            {"name": "litellm", "repo": "o/litellm", "secrets": {"litellm-secrets": {"KEY": "generate:32"}}},
            {"name": "kobo", "repo": "o/kobo",
             "secrets": {"kobo-config": {"config.yaml": f"template:{tmp_path}/kobo.tmpl", "other": "generate:32"}}},
        ],
    })
    lines: list[str] = []
    opts = Options(stack_dir=tmp_path, repo_root=tmp_path, poll_seconds=0, rollout_seconds=0.5, say=lines.append)
    inst = Installer(stack, Clients(gojira=FakeGojira(), kubectl=kubectl, github=FakeGitHub()), opts)
    return inst.config(names, write), lines


def test_a_config_that_matches_its_template_is_left_alone(tmp_path):
    kubectl = FakeKubectl()
    kubectl.secrets[("kobo", "kobo-config")] = {
        "config.yaml": 'gojira_token: tok-123\nruntime_image: runtime:v2\ndb_url: postgresql://kept\n'
                       'operators: [a@example.com]\n',
        "other": "made-once"}
    report, lines = _config(tmp_path, kubectl, write=True)
    assert "kobo: secret kobo-config/config.yaml matches its template" in report.done
    assert not [c for c in kubectl.calls if c.startswith(("secret:", "restart:"))]
    # an app with no template in its Secrets is not looked at, and a generated value is never made again
    assert not [ln for ln in lines if "litellm" in ln]


def test_a_changed_template_is_named_first_and_written_only_when_asked(tmp_path):
    """The template's value wins for each key it names. A key it leaves as
    `<...>` keeps the running value, a key only the running file has is kept,
    and the Secret's other keys go back as they were. Key names are said,
    values never."""
    live = ('gojira_token: tok-123\nruntime_image: runtime:v1\ndb_url: postgresql://user:hunter2@db/kobo\n'
            'added_by_hand: keep-me\n')
    kubectl = FakeKubectl()
    kubectl.secrets[("kobo", "kobo-config")] = {"config.yaml": live, "other": "made-once"}

    report, lines = _config(tmp_path, kubectl, names=["kobo"])
    said = "\n".join(lines)
    assert "would change: config.yaml (new: operators; changed: runtime_image)" in said and "Nothing written" in said
    assert "kept from the running file: db_url" in said and "only in the running file, kept: added_by_hand" in said
    assert kubectl.secrets[("kobo", "kobo-config")]["config.yaml"] == live and "restart:kobo/kobo" not in kubectl.calls
    for secret in ("hunter2", "tok-123", "keep-me", "made-once"):
        assert secret not in said

    report, lines = _config(tmp_path, kubectl, names=["kobo"], write=True)
    now = kubectl.secrets[("kobo", "kobo-config")]
    assert yaml.safe_load(now["config.yaml"]) == {
        "gojira_token": "tok-123", "runtime_image": "runtime:v2", "db_url": "postgresql://user:hunter2@db/kobo",
        "operators": ["a@example.com"], "added_by_hand": "keep-me"}
    assert now["other"] == "made-once"
    assert kubectl.calls[-2:] == ["secret:kobo/kobo-config", "restart:kobo/kobo"]
    assert "kobo: restarted to read secret kobo-config" in report.done and "kobo: 1/1 pods ready" in report.done
    assert "hunter2" not in "\n".join(lines)


def test_a_file_with_nothing_to_carry_over_is_the_template_as_written(tmp_path):
    kubectl = FakeKubectl()
    kubectl.secrets[("kobo", "kobo-config")] = {
        "config.yaml": "gojira_token: tok-123\nruntime_image: runtime:v1\ndb_url: x\noperators: [a@example.com]\n",
        "other": "made-once"}
    (tmp_path / "plain.tmpl").write_text('# kept comment\ngojira_token: "{gojira_token}"\nruntime_image: runtime:v2\n'
                                         "db_url: x\noperators: [a@example.com]\n")
    stack = Stack.model_validate({
        "cluster": {"name": "c", "gcp_project": "proj", "location": "us-central1"},
        "apps": [{"name": "kobo", "repo": "o/kobo",
                  "secrets": {"kobo-config": {"config.yaml": f"template:{tmp_path}/plain.tmpl"}}}]})
    opts = Options(stack_dir=tmp_path, repo_root=tmp_path, poll_seconds=0, rollout_seconds=0.5, say=lambda _: None)
    Installer(stack, Clients(gojira=FakeGojira(), kubectl=kubectl, github=FakeGitHub()), opts).config(write=True)
    assert kubectl.secrets[("kobo", "kobo-config")]["config.yaml"].startswith('# kept comment\ngojira_token: "tok-123"')


def test_a_value_the_template_leaves_to_the_running_file_must_be_there(tmp_path):
    kubectl = FakeKubectl()
    kubectl.secrets[("kobo", "kobo-config")] = {"config.yaml": "gojira_token: tok-123\n", "other": "made-once"}
    with pytest.raises(ToolError, match="kobo: secret kobo-config/config.yaml: the template leaves db_url to the "
                                        "running file, which has no value for it"):
        _config(tmp_path, kubectl, write=True)
    assert not [c for c in kubectl.calls if c.startswith("secret:")]


def test_before_the_install_there_is_nothing_to_write_again(tmp_path):
    report, _ = _config(tmp_path, FakeKubectl(), write=True)
    assert "kobo: secret kobo-config is not there yet; install makes it" in report.done
    with pytest.raises(ToolError, match="not in the stack file: nope"):
        _config(tmp_path, FakeKubectl(), names=["nope"])


def test_a_secret_key_with_a_dot_is_read_whole(monkeypatch):
    """`config.yaml` is a path step to JSONPath unless its dot is escaped;
    unescaped, the key read back empty."""
    seen = []

    def fake_run(args, *, stdin=None, check=True, timeout=60, env=None):
        seen.append(args[-1])
        return base64.b64encode(b"a: 1\n").decode()
    monkeypatch.setattr(clients, "_run", fake_run)
    monkeypatch.setattr(clients.shutil, "which", lambda name: "/usr/bin/kubectl")
    assert clients.KubectlCLI("ctx", env={}).secret_value("kobo", "kobo-config", "config.yaml") == "a: 1\n"
    assert seen == ["jsonpath={.data.config\\.yaml}"]


def test_the_command_line_only_writes_when_told(monkeypatch, tmp_path):
    from stack import cli, runs
    from stack.steps import Report

    stack_file = tmp_path / "s.yaml"
    stack_file.write_text("cluster: {name: c, gcp_project: p, location: l}\napps: [{name: kobo, repo: o/kobo}]\n")
    calls = []

    def perform(target, action, apps, **kw):
        calls.append((action, apps, kw["write"]))
        return Report()
    monkeypatch.setattr(runs, "perform", perform)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    assert cli.main(["config", str(stack_file), "kobo"]) == 0
    assert cli.main(["config", str(stack_file), "kobo", "--write"]) == 0
    assert calls == [("config", ["kobo"], False), ("config", ["kobo"], True)]
