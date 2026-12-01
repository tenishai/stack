"""The kubectl wrapper's per-call timeout versus the waits kubectl is asked for."""

from stack import clients


def test_restart_waits_as_long_as_it_asks_kubectl_to(monkeypatch):
    """`rollout status --timeout=300s` under a sixty-second wrapper stopped the
    stranger's run with "did not answer in 60s" while cabal's pod was Pending."""
    seen = []

    def fake_run(args, *, stdin=None, check=True, timeout=60, env=None):
        seen.append((args[-2:], timeout))
        return ""
    monkeypatch.setattr(clients, "_run", fake_run)
    monkeypatch.setattr(clients.shutil, "which", lambda name: "/usr/bin/kubectl")
    clients.KubectlCLI("ctx", env={}).restart("cabal", "cabal")
    waits = [t for args, t in seen if "--timeout=300s" in args]
    assert waits and waits[0] >= 300
