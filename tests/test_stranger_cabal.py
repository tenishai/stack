"""What the stranger run of 2026-12-13 found at cabal: a generated master key
Fernet refused, and a run that died when its tunnel to Gojira dropped."""

import base64

import httpx
import pytest

from stack.clients import HttpGojira
from stack.model import App, Source
from stack.steps import Clients, Installer, Options
from tests.fakes import FakeGitHub, FakeGojira, FakeKubectl


def test_a_generated_key_is_one_fernet_reads(tmp_path):
    """cabal's master key is a Fernet key: 32 bytes, url-safe base64. Standard
    base64 put a "+" or "/" in it three times in four and cabal 0.7 refused to
    start. Many keys, each one Fernet must accept."""
    cryptography = pytest.importorskip("cryptography.fernet")
    inst = Installer(None, Clients(gojira=FakeGojira(), kubectl=FakeKubectl(), github=FakeGitHub()),  # type: ignore[arg-type]
                     Options(stack_dir=tmp_path, repo_root=tmp_path))
    app = App.model_validate({"name": "cabal", "repo": "tenishai/cabal"})
    for i in range(64):
        key = inst._generated(app, Source.parse(f"generate:32:k{i}"))
        cryptography.Fernet(key)                       # raises on a key it cannot read
        assert len(base64.urlsafe_b64decode(key)) == 32


class _Pf:
    def __init__(self):
        self.terminated = False

    def terminate(self):
        self.terminated = True


class _Client:
    """httpx.Client's get, failing the first non-health call with a reset."""

    def __init__(self):
        self.calls: list[str] = []
        self.failed = False

    def get(self, path, **kw):
        self.calls.append(path)
        if path != "/healthz" and not self.failed:
            self.failed = True
            raise httpx.ReadError("[Errno 54] Connection reset by peer")
        return httpx.Response(200, json={"id": 2, "name": "cabal", "status": "provisioning"},
                              request=httpx.Request("GET", path))


def _gojira(pf=True):
    g = HttpGojira.__new__(HttpGojira)
    g._kubectl, g._ns, g._port, g.url = FakeKubectl(), "gojira", 18097, "http://127.0.0.1:18097"
    g._pf = _Pf() if pf else None
    g._client = _Client()
    from stack.clients import _Reconnecting
    g._http = _Reconnecting(g)
    reopened = []
    g._kubectl.port_forward = lambda ns, target, local, remote: reopened.append(target) or _Pf()  # type: ignore[method-assign]
    return g, reopened


def test_a_dropped_tunnel_is_reopened_and_the_call_answers():
    g, reopened = _gojira()
    first_pf = g._pf
    row = g.app(2)
    assert row.status == "provisioning"
    assert first_pf.terminated and reopened == ["svc/gojira"]
    assert g._client.calls == ["/api/v1/apps/2", "/healthz", "/api/v1/apps/2"]


def test_a_front_door_that_drops_says_so():
    g, _ = _gojira(pf=False)
    from stack.clients import ToolError
    with pytest.raises(ToolError, match="dropped the connection"):
        g.app(2)


def test_a_dotted_configmap_key_is_read_back_by_its_name(monkeypatch):
    """`{.data.identity.toml}` is a two-step path to JSONPath and reads back
    empty, so every rerun rewrote cabal's configmap and restarted cabal."""
    from stack.clients import KubectlCLI
    k = KubectlCLI.__new__(KubectlCLI)
    seen = []
    monkeypatch.setattr(KubectlCLI, "_k", lambda self, *a, **kw: seen.append(a) or "body\n")
    assert k.configmap_value("cabal", "cabal-config", "identity.toml") == "body"
    assert seen[0][-1] == "jsonpath={.data.identity\\.toml}"


def test_an_unchanged_configmap_is_left_alone_on_a_rerun(tmp_path):
    """A value read back trimmed is not a change from the file's text with its
    final newline: no rewrite, no restart."""
    from tests.test_steps import _stack
    (tmp_path / "identity.toml").write_text("[cabal]\nx = 1\n")
    stack = _stack(tmp_path, [{"name": "cabal", "repo": "tenishai/cabal",
                               "configmaps": {"cabal-config": {"identity.toml": "file:identity.toml"}}}])
    kubectl = FakeKubectl(ready={"cabal": (1, 1)})
    kubectl.configmaps[("cabal", "cabal-config")] = {"identity.toml": "[cabal]\nx = 1"}
    kubectl.configmap_value = lambda ns, name, key: kubectl.configmaps[(ns, name)][key].strip()  # type: ignore[method-assign]
    inst = Installer(stack, Clients(gojira=FakeGojira(), kubectl=kubectl, github=FakeGitHub()),
                     Options(stack_dir=tmp_path, repo_root=tmp_path, say=lambda *_: None))
    inst.apply_configmaps(stack.apps[0])
    assert not [c for c in kubectl.calls if c.startswith(("configmap:", "restart"))]
