"""Preflight names what is missing, in the operator's words, and grants nothing."""

import os
import stat
import sys

from stack.clients import AppRow
from stack.model import Stack
from stack.preflight import check_cluster, check_files, check_github, check_tools, preflight
from stack.runs import Target
from tests.fakes import FakeGitHub, FakeGojira, FakeKubectl


def _stack(tmp_path, text):
    path = tmp_path / "stack.yaml"
    path.write_text("cluster: {name: c, gcp_project: p, location: us-central1}\n" + text)
    return Stack.load(path), Target(stack_file=path, repos=tmp_path / "repos")


def _by(checks, what):
    return next(c for c in checks if c.what == what)


def test_every_named_file_must_exist(tmp_path):
    (tmp_path / "ident.toml").write_text("x")
    (tmp_path / "es.yaml").write_text("x")
    (tmp_path / "repos" / "kobo" / "k8s" / "cluster").mkdir(parents=True)
    (tmp_path / "repos" / "kobo" / "k8s" / "cluster" / "rbac.yaml").write_text("x")
    stack, target = _stack(tmp_path, """
apps:
  - name: cabal
    repo: o/cabal
    configmaps: {cabal-config: {identity.toml: file:ident.toml}}
    secrets: {s: {pem: "file:~/nowhere/app.pem"}}
  - name: kobo
    repo: o/kobo
    image: r/kobo:v1
    deploy_repo: o/kobo-deploy
    cluster_objects: [k8s/cluster/rbac.yaml]
    base_files: [es.yaml, missing-es.yaml]
""")
    checks = check_files(stack, target)
    assert _by(checks, "cabal: file:ident.toml").status == "ok"
    missing = _by(checks, "cabal: file:~/nowhere/app.pem")
    assert missing.status == "warn" and "pauses" in missing.detail and "app.pem" in missing.detail   # criterion 5
    assert _by(checks, "kobo: k8s/cluster/rbac.yaml").status == "ok"
    assert _by(checks, "kobo: es.yaml").status == "ok"
    assert _by(checks, "kobo: missing-es.yaml").status == "fail"


def test_tools_are_asked_for_only_when_the_stack_needs_them(tmp_path):
    stack, target = _stack(tmp_path, "apps:\n  - {name: litellm, repo: o/litellm}\n")
    checks = check_tools(stack, target, which=lambda t: f"/usr/bin/{t}" if t != "crane" else None)
    assert [c.what for c in checks] == ["kubectl", "gh"]           # no image app: crane not asked for
    stack, target = _stack(tmp_path, """
apps:
  - {name: cabal, repo: o/cabal, bootstrap: cabal}
  - {name: kobo, repo: o/kobo, image: r/kobo:v1, deploy_repo: o/kobo-deploy}
""")
    checks = check_tools(stack, target, which=lambda t: f"/usr/bin/{t}" if t != "crane" else None)
    assert _by(checks, "crane").status == "fail" and "brew install crane" in _by(checks, "crane").detail
    assert not [c for c in checks if c.what == "cbl"]     # cabal is spoken to over HTTP: no binary to ask for


def test_github_names_the_sso_gap_and_the_repos_it_cannot_see(tmp_path):
    stack, _ = _stack(tmp_path, """
apps:
  - {name: litellm, repo: tenishai/litellm-deploy}
  - {name: kobo, repo: tenishai/kobo, image: r/kobo:v1, deploy_repo: acme/infra-kobo-deploy}
""")
    gh = FakeGitHub(repos={"tenishai/litellm-deploy": {}})
    gh.org_denied["acme"] = "your gh token has no SSO grant for acme: Configure SSO -> Authorize"
    checks = check_github(stack, gh)
    assert _by(checks, "gh login").detail == "logged in as tester"
    assert _by(checks, "gh: tenishai").status == "ok"
    assert _by(checks, "gh: acme").status == "fail" and "SSO grant" in _by(checks, "gh: acme").detail
    assert _by(checks, "litellm: tenishai/litellm-deploy").status == "ok"
    deploy = _by(checks, "kobo: acme/infra-kobo-deploy")
    assert deploy.status == "warn" and "Install makes it" in deploy.detail
    gh.repos.clear()
    assert _by(check_github(stack, gh), "litellm: tenishai/litellm-deploy").status == "fail"
    gh.user = ""
    assert [c.status for c in check_github(stack, gh)] == ["fail"]


def test_cluster_rows_say_what_each_app_needs_next(tmp_path):
    stack, _ = _stack(tmp_path, """
apps:
  - {name: litellm, repo: o/litellm}
  - {name: cabal, repo: o/cabal}
  - {name: kobo, repo: o/kobo, image: "r/kobo@sha256:" + "b" * 64, deploy_repo: o/kobo-deploy}
  - {name: bab, repo: o/bab, image: "r/bab@sha256:" + "c" * 64, deploy_repo: o/bab-deploy}
""".replace('"r/kobo@sha256:" + "b" * 64', "r/kobo@sha256:" + "b" * 64)
      .replace('"r/bab@sha256:" + "c" * 64', "r/bab@sha256:" + "c" * 64))
    gojira = FakeGojira(apps=[
        AppRow(1, "cabal", "awaiting_pr", "https://github.com/o/cabal/pull/9"),
        AppRow(2, "kobo", "active"), AppRow(3, "bab", "failed"),
    ])
    kubectl = FakeKubectl(ready={"cabal": (1, 2), "bab": (0, 0)},
                          images={"kobo": "r/kobo:v1@sha256:" + "a" * 64, "cabal": "r/cabal:dev"})
    kubectl.images["bab"] = "r/bab@sha256:" + "c" * 64
    checks = check_cluster(stack, kubectl, gojira)
    assert _by(checks, "litellm: Gojira").status == "warn" and "Install" in _by(checks, "litellm: Gojira").detail
    assert "pull/9" in _by(checks, "cabal: Gojira").detail
    assert _by(checks, "cabal: pods").status == "warn" and "1/2" in _by(checks, "cabal: pods").detail
    assert _by(checks, "cabal: image").detail == "runs cabal:dev"   # built from source: shown, not judged
    assert _by(checks, "kobo: Gojira").status == "ok"
    pin = _by(checks, "kobo: image")
    assert pin.status == "warn" and "Upgrade" in pin.detail and "sha256:aaaaaaaaaaaa" in pin.detail
    assert _by(checks, "bab: Gojira").status == "fail"
    assert _by(checks, "bab: pods").status == "warn" and "none" in _by(checks, "bab: pods").detail
    assert _by(checks, "bab: image").status == "ok"


def test_the_whole_preflight_turns_a_strangers_shell_into_rows_not_tracebacks(tmp_path, monkeypatch):
    """kubectl on a context without Gojira, gh not logged in, no crane: three
    rows that say so, in seconds, with nothing on the cluster touched."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool, body in (("kubectl", 'case "$*" in *current-context*) echo elsewhere;; esac\nexit 1\n'),
                       ("gh", "exit 1\n")):
        f = bindir / tool
        f.write_text("#!/usr/bin/env bash\n" + body)
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}:{os.path.dirname(sys.executable)}")
    stack, target = _stack(tmp_path, """
apps:
  - {name: kobo, repo: o/kobo, image: r/kobo:v1, deploy_repo: o/kobo-deploy}
""")
    checks = preflight(stack, target)
    assert _by(checks, "kubectl").status == "ok"
    assert _by(checks, "crane").status == "fail"
    assert _by(checks, "gh login").status == "fail" and "not logged in" in _by(checks, "gh login").detail
    gojira = _by(checks, "Gojira")
    assert gojira.status == "fail" and "has no namespace 'gojira'" in gojira.detail and "KUBECONFIG" in gojira.detail
    assert not any(c.what.startswith("kobo: Gojira") for c in checks)


def test_sign_in_is_a_row_that_says_how_the_room_treats_people(tmp_path):
    """stack#41: the installer wrote `allow_unauthenticated: true` and nothing on
    the page said so. The row says it in words: open on purpose behind the
    port-forward (ok), signed in (ok), signed in with no operator (warn), or a
    template kobo would refuse to boot (fail)."""
    from stack.preflight import check_sign_in
    stack, target = _stack(tmp_path, """
apps:
  - {name: kobo, repo: o/kobo, image: r/kobo:v1, deploy_repo: "acme/infra-kobo-deploy",
     secrets: {kobo-config: {config.yaml: "template:kobo.tmpl"}}}
  - {name: litellm, repo: o/litellm, image: r/litellm:v1, deploy_repo: "acme/infra-litellm-deploy",
     configmaps: {litellm-config: {config.yaml: "template:litellm.tmpl"}}}
""")
    target.values = {"org": "acme", "project": "acme-agents", "region": "us-central1",
                     "cluster": "gojira-sandbox", "operator": "me@example.com"}
    (tmp_path / "litellm.tmpl").write_text("model_list: []\n")      # no sign-in setting: no row
    (tmp_path / "kobo.tmpl").write_text('iap_audience: ""\nallow_unauthenticated: true\noperators: ["{operator}"]\n')
    rows = check_sign_in(stack, target)
    assert [r.what for r in rows] == ["kobo: sign-in"]
    row = rows[0]
    assert row.status == "ok" and row.detail.startswith("open on purpose")
    assert "the only way in" in row.detail and "me@example.com will be its operator" in row.detail
    assert "give it a sign-in first" in row.detail
    # kobo refuses to boot a room with no sign-in that does not say it is open on purpose
    (tmp_path / "kobo.tmpl").write_text('iap_audience: ""\n')
    row = _by(check_sign_in(stack, target), "kobo: sign-in")
    assert row.status == "fail" and "refuse to boot" in row.detail and "allow_unauthenticated: true" in row.detail
    # a signed-in room names its provider and its operators
    (tmp_path / "kobo.tmpl").write_text('sign_in: {issuer: "https://accounts.google.com", client_id: x}\n'
                                        'operators: ["{operator}", "ops@example.com"]\n')
    row = _by(check_sign_in(stack, target), "kobo: sign-in")
    assert row.status == "ok" and row.detail == ("signs people in with https://accounts.google.com; "
                                                 "operators: me@example.com, ops@example.com")
    # a signed-in room with nobody to administer it is kobo's own boot ERROR
    (tmp_path / "kobo.tmpl").write_text('iap_audience: "/projects/1/global/backendServices/2"\n')
    row = _by(check_sign_in(stack, target), "kobo: sign-in")
    assert row.status == "warn" and "behind an identity proxy" in row.detail and "nobody is an operator" in row.detail
    # the profile not filled in yet: a template that names a token cannot be read, so no row
    (tmp_path / "kobo.tmpl").write_text('iap_audience: ""\nallow_unauthenticated: true\noperators: ["{operator}"]\n')
    target.values = {}
    assert check_sign_in(stack, target) == []


def test_the_org_config_repo_an_app_reads_at_boot_is_a_row(tmp_path):
    """Shaz: "there's nothing in the installer that tells me what needs to be
    there". kobo reads <org>/kobo-config at boot and never makes a fresh one when
    the name answers; Check says whether it is absent (kobo makes it), this
    install's, another install's (with what it names), or a rename forward."""
    from stack.preflight import check_org_repos
    (tmp_path / "kobo.tmpl").write_text('github_org: "{org}"\norg_repo: "{org}/kobo-config"\ngcp_project: "{project}"\n')
    stack, target = _stack(tmp_path, """
apps:
  - {name: kobo, repo: o/kobo, image: r/kobo:v1, deploy_repo: "{org}/infra-kobo-deploy",
     secrets: {kobo-config: {config.yaml: "template:kobo.tmpl"}}}
""".replace("{org}", "acme"))
    target.values = {"org": "acme", "project": "acme-agents", "region": "us-central1", "cluster": "gojira-sandbox"}
    gh = FakeGitHub()
    row = _by(check_org_repos(stack, target, gh), "kobo: org config acme/kobo-config")
    assert row.status == "ok" and "first run makes it" in row.detail
    gh.repos["acme/kobo-config"] = {"org.yaml": "gcp_project: acme-agents\ngojira_cluster: gojira-sandbox\n"}
    row = _by(check_org_repos(stack, target, gh), "kobo: org config acme/kobo-config")
    assert row.status == "ok" and "names this install" in row.detail
    gh.repos["acme/kobo-config"] = {"org.yaml": "gcp_project: other-project\ngojira_cluster: other-cluster\n"}
    row = _by(check_org_repos(stack, target, gh), "kobo: org config acme/kobo-config")
    assert row.status == "warn" and "gcp_project=other-project" in row.detail and "reads it at boot" in row.detail
    del gh.repos["acme/kobo-config"]
    gh.forwards["acme/kobo-config"] = "acme/kobo-config-old-2026-08"
    row = _by(check_org_repos(stack, target, gh), "kobo: org config acme/kobo-config")
    assert row.status == "fail" and "forwards to acme/kobo-config-old-2026-08" in row.detail
    # the four not set yet: nothing to name, no row, no error
    target.values = {}
    assert check_org_repos(stack, target, gh) == []


def test_a_config_with_no_settings_repository_is_a_row(tmp_path):
    """From kobo 0.3.139 a room with an organization and no `org_repo` runs on its
    own file, once that file names its two catalogs. Check says so, and says
    which one is blank when kobo would start with no catalogs."""
    from stack.preflight import check_settings
    stack, target = _stack(tmp_path, """
apps:
  - {name: kobo, repo: o/kobo, image: r/kobo:v1, deploy_repo: "acme/infra-kobo-deploy",
     secrets: {kobo-config: {config.yaml: "template:kobo.tmpl"}}}
""")
    target.values = {"org": "acme", "project": "acme-agents", "region": "us-central1", "cluster": "gojira-sandbox"}
    (tmp_path / "kobo.tmpl").write_text('github_org: "{org}"\nskills_bucket: "{project}-skills"\n'
                                        'personas_bucket: "{project}-personas"\n')
    row = _by(check_settings(stack, target), "kobo: settings")
    assert row.status == "ok" and "reads no repository at start" in row.detail
    (tmp_path / "kobo.tmpl").write_text('github_org: "{org}"\nskills_bucket: "{project}-skills"\n')
    row = _by(check_settings(stack, target), "kobo: settings")
    assert row.status == "fail" and "leaves personas_bucket blank" in row.detail
    # a template that names a settings repository has its own row; no organization needs neither
    (tmp_path / "kobo.tmpl").write_text('github_org: "{org}"\norg_repo: "{org}/kobo-config"\n')
    assert check_settings(stack, target) == []
    (tmp_path / "kobo.tmpl").write_text('github_org: ""\n')
    assert check_settings(stack, target) == []


def test_skills_are_a_row_naming_where_they_go_and_the_missing_publisher(tmp_path):
    """Shaz: "where are the skills coming from?" None ship with kobo; they go in
    <org>/kobo-skills and reach the bucket through that repo's publish workflow,
    which has no cloud identity in a stranger's template. The row says so, and
    says how to publish by hand until one is set."""
    from stack.preflight import check_skills
    (tmp_path / "kobo.tmpl").write_text('github_org: "{org}"\nskills_repo: kobo-skills\n'
                                         'skills_bucket: "{project}-kobo-skills"\n')
    stack, target = _stack(tmp_path, """
apps:
  - {name: kobo, repo: o/kobo, image: r/kobo:v1, deploy_repo: "acme/infra-kobo-deploy",
     secrets: {kobo-config: {config.yaml: "template:kobo.tmpl"}}}
""")
    target.values = {"org": "acme", "project": "acme-agents", "region": "us-central1", "cluster": "gojira-sandbox"}
    gh = FakeGitHub()
    row = _by(check_skills(stack, target, gh), "kobo: skills acme/kobo-skills")
    assert row.status == "warn" and "none ship with kobo" in row.detail
    assert "kobo's first run makes it" in row.detail and "--bucket acme-agents-kobo-skills" in row.detail
    gh.repos["acme/kobo-skills"] = {"README.md": ""}
    row = _by(check_skills(stack, target, gh), "kobo: skills acme/kobo-skills")
    assert row.status == "warn" and "(exists)" in row.detail
    (tmp_path / "kobo.tmpl").write_text('github_org: "{org}"\nskills_repo: kobo-skills\n'
                                         'skills_bucket: "{project}-kobo-skills"\n'
                                         'skills_publish_wif_provider: projects/1/locations/global/workloadIdentityPools/p/providers/g\n'
                                         'skills_publish_service_account: skills@acme-agents.iam.gserviceaccount.com\n')
    row = _by(check_skills(stack, target, gh), "kobo: skills acme/kobo-skills")
    assert row.status == "ok" and "as skills@acme-agents.iam.gserviceaccount.com" in row.detail
    target.values = {}
    assert check_skills(stack, target, gh) == []


def test_no_cluster_yet_is_a_warn_naming_what_install_gojira_makes(tmp_path, monkeypatch):
    """The stranger's Check before the cluster exists said FAIL "has no namespace
    'gojira'. Is KUBECONFIG the install's…": a riddle for a cluster terraform has
    not made yet. With the env file saying terraform makes it, the row is a warn
    in plain words, said once: no row per app repeats it."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    f = bindir / "kubectl"
    f.write_text("#!/usr/bin/env bash\nexit 1\n")
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}:{os.path.dirname(sys.executable)}")
    stack, target = _stack(tmp_path, """
apps:
  - {name: kobo, repo: o/kobo, image: r/kobo:v1, deploy_repo: o/kobo-deploy}
""")
    env = tmp_path / "gojira.env"
    env.write_text("PROJECT=my-proj\nREGION=us-central1\nCLUSTER=gojira-sandbox\nGOJIRA_TERRAFORM=1\n")
    target.env_file = env
    checks = preflight(stack, target)
    gojira = _by(checks, "Gojira")
    assert gojira.status == "warn" and gojira.detail.startswith("no cluster yet: Install Gojira makes gojira-sandbox in my-proj (us-central1)")
    assert not [c for c in checks if c.what == "kobo: Gojira"]   # said once, not once per app
    assert "KUBECONFIG" not in gojira.detail


def test_the_apps_key_is_read_where_the_app_card_stored_it(tmp_path):
    """file:{app_pem}: the stack file names no place for the App's key; the path
    comes from the env file the App card wrote. The stranger kept his key at
    ~/tenish-room.pem and the file said ~/.config/stack/github-app.pem."""
    from stack.preflight import check_files
    key = tmp_path / "keys" / "app.pem"
    key.parent.mkdir()
    key.write_text("-----BEGIN RSA PRIVATE KEY-----\nx\n")
    stack, target = _stack(tmp_path, """
apps:
  - {name: kobo, repo: o/kobo, image: r/kobo:v1, deploy_repo: o/kobo-deploy,
     secrets: {kobo-github: {private-key.pem: "file:{app_pem}"}}}
""")
    row = _by(check_files(stack, target), "kobo: file:{app_pem}")
    assert row.status == "warn" and "App card" in row.detail                 # no env file: not set yet
    env = tmp_path / "gojira.env"
    env.write_text(f"GOJIRA_GITHUB_APP_PEM={key}\n")
    target.env_file = env
    assert _by(check_files(stack, target), "kobo: file:{app_pem}").status == "ok"
    key.unlink()
    row = _by(check_files(stack, target), "kobo: file:{app_pem}")
    assert row.status == "warn" and str(key) in row.detail                   # named, but not there


def test_an_empty_cluster_is_a_plain_word_and_every_row_runs(tmp_path, monkeypatch):
    """Criterion 2 (Ember 09): a reachable cluster with no gojira namespace is a
    plain warn ("no Gojira on this cluster yet"), not the refusal, and every other
    row still ran; the apps get no row, Gojira itself is what is missing. This is
    the case `preflight` used to refuse on and return early (no app rows).
    The fake kubectl answers `get ns --no-headers` with a list that lacks gojira,
    so the cluster is reachable but empty."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    # reachable cluster: `get ns` lists (no gojira); `get ns gojira` not-found; current-context works
    kubectl_body = """
if [[ "$*" == *"--no-headers"* ]]; then echo "default kube-system"; exit 0; fi
case "$*" in *current-context*) echo fake-context;; esac
exit 1
"""
    (bindir / "kubectl").write_text("#!/bin/bash\n" + kubectl_body)
    (bindir / "kubectl").chmod((bindir / "kubectl").stat().st_mode | stat.S_IEXEC)
    (bindir / "gh").write_text("#!/bin/bash\nexit 1\n")
    (bindir / "gh").chmod((bindir / "gh").stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}:{os.path.dirname(sys.executable)}")
    stack, target = _stack(tmp_path, """
apps:
  - {name: kobo, repo: o/kobo, image: r/kobo:v1, deploy_repo: o/kobo-deploy}
""")
    checks = preflight(stack, target)
    by = {c.what: c for c in checks}
    # the Gojira row is a plain warn, not the refusal
    assert by["Gojira"].status == "warn" and "no Gojira on this cluster yet" in by["Gojira"].detail
    # every other row still ran
    assert by["kubectl"].status == "ok"
    # no app row: Gojira itself is what is missing, said once
    assert not [c for c in checks if c.what == "kobo: Gojira"]


def test_an_unconnected_app_on_an_installed_go_jira_keeps_the_old_words(tmp_path):
    """Ember 10 item 1: `check_cluster` says `not connected; Install does it` for
    an app with no Gojira row, whatever cluster it runs against — that is the
    common case (a Gojira is there, this app is not on it: Install *the app*, not
    Gojira). The `Install Gojira first` words belong only to the empty-cluster
    branch of `preflight`, which supplies them itself. A prod-the-day-someone-adds
    a-sixth-app cluster: namespace present, a Gojira with no apps, an app not on it."""
    from tests.fakes import FakeGojira, FakeKubectl
    stack, target = _stack(tmp_path, """
apps:
  - {name: kobo, repo: o/kobo, image: r/kobo:v1, deploy_repo: o/kobo-deploy}
""")
    kc = FakeKubectl()
    kc.ns_set.add(stack.gojira.namespace)   # the namespace is there (Gojira is installed)
    gojira = FakeGojira(apps=[])           # ...but this app is not on it
    checks = check_cluster(stack, kc, gojira)
    kobo = _by(checks, "kobo: Gojira")
    assert kobo.status == "warn"
    assert "not connected" in kobo.detail
    assert "Install Gojira" not in kobo.detail   # the wrong action in the common case


def test_an_empty_fake_cluster_warns_not_refuses(monkeypatch, tmp_path):
    """Ember 10 item 2: `preflight` on an empty cluster, through the real code path
    with `KubectlCLI` patched to a `FakeKubectl` that has no gojira namespace.
    This calls `KubectlCLI.namespaces()` — the method the fake's old
    `self.namespaces` set shadowed (`TypeError: 'set' object is not callable` at
    811e21f), so it is the test that proves the rename, not the shell-kubectl
    second test. The row is a warn, not a refusal.
    Note on the negative proof: this passes at 811e21f *if HEAD's fakes.py ships
    with it* (the rename is the fix, so the fake has to be the old one for the
    proof to fail) — copy the test file but keep the parent's fakes.py to see it
    fail with the TypeError."""
    import stack.preflight as pf

    empty = FakeKubectl()   # no namespaces at all
    monkeypatch.setattr(pf, "KubectlCLI", lambda *a, **k: empty)
    # a real gh not logged in is fine; this test is about the cluster row
    stack, target = _stack(tmp_path, """
apps:
  - {name: kobo, repo: o/kobo, image: r/kobo:v1, deploy_repo: o/kobo-deploy}
""")
    checks = preflight(stack, target)
    gojira = _by(checks, "Gojira")
    assert gojira.status == "warn" and "no Gojira on this cluster yet" in gojira.detail
    # no app row: Gojira itself is what is missing, said once
    assert not [c for c in checks if c.what == "kobo: Gojira"]


def test_kubectlcli_namespaces_returns_str_not_bytes(tmp_path, monkeypatch):
    """Ember 10 item 0 / 11 item 0: the real `KubectlCLI.namespaces()` must return
    a `list[str]`, not a `list[bytes]` — `subprocess.run` without `text=True`
    returns `r.stdout` as bytes, so every entry was `b"gojira"` and
    `stack.gojira.namespace not in listed` was always true (a cluster that runs
    Gojira reported as empty). A kubectl on PATH that lists three namespaces:
    the gojira one is recognised as present (str, not bytes)."""
    from stack.clients import KubectlCLI

    bindir = tmp_path / "bin"
    bindir.mkdir()
    # real `get ns --no-headers` lists one namespace per line
    script = "#!/bin/bash\n"
    script += 'if [[ "$*" == *"--no-headers"* ]]; then '
    script += "printf 'default\\ngojira\\nkube-system\\n'\n"
    script += "exit 0; fi\nexit 0\n"
    (bindir / "kubectl").write_text(script)
    (bindir / "kubectl").chmod((bindir / "kubectl").stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}:{os.path.dirname(sys.executable)}")
    k = KubectlCLI(env={})
    ns = k.namespaces()
    assert ns is not None
    assert all(isinstance(n, str) for n in ns)   # the bytes bug
    assert ns == ["default", "gojira", "kube-system"]


def test_preflight_reaches_open_gojira_when_the_cluster_lists_go_jira(tmp_path, monkeypatch):
    """Ember 10 item 0 / 11 item 0: with `text=True`, a cluster that lists the
    gojira namespace is NOT the empty case, so `preflight` reaches `open_gojira`
    (the Gojira row is whatever `open_gojira` says, not the warn). Here the
    listing has gojira, so the warn row must be absent; `open_gojira` is patched
    to a known-good Gojira so the row is the ok row with its version.
    Note on the negative proof (Ember 12): at 5e4e998 this test PASSES — its
    negative there is that the old `FakeGojira` had no `url` attribute (the ok row
    builds `f"context {…}, {gojira.url}"`), not the bytes bug. So it pins the
    *branch* (reachable cluster → open_gojira, not the warn), not the bytes fix;
    the bytes bug is pinned by `test_kubectlcli_namespaces_returns_str_not_bytes`
    alone (a real kubectl on PATH). Don't count this as a second bytes proof."""
    import stack.preflight as pf

    kc = FakeKubectl(ready={"gojira": (1, 1)})
    kc.ns_set.add("gojira")                       # the cluster lists gojira
    monkeypatch.setattr(pf, "KubectlCLI", lambda *a, **k: kc)
    monkeypatch.setattr(pf, "open_gojira", lambda *a, **k: (kc, FakeGojira(version="v1.3.1")))
    stack, target = _stack(tmp_path, """
apps:
  - {name: kobo, repo: o/kobo, image: r/kobo:v1, deploy_repo: o/kobo-deploy}
""")
    checks = preflight(stack, target)
    gojira = _by(checks, "Gojira")
    # reached open_gojira: an ok row naming the context (NOT the empty-case warn)
    assert gojira.status == "ok" and "context" in gojira.detail
    assert "no Gojira on this cluster yet" not in gojira.detail
    # the app row ran (a Gojira is there, so the app gets its own row)
    assert _by(checks, "kobo: Gojira") is not None


def test_a_cluster_object_with_no_clone_is_read_from_github_not_a_stop(tmp_path):
    """check_files: a stranger clones nothing; the upstream's cluster object is
    read from GitHub at run time, so its row is ok with a note, not a fail."""
    from stack.model import Stack
    from stack.preflight import check_files
    from stack.runs import Target

    f = tmp_path / "s.yaml"
    f.write_text("cluster: {name: c, gcp_project: p, location: l}\n"
                 "apps:\n  - {name: kobo, repo: tenishai/kobo, cluster_objects: [k8s/cluster/rbac.yaml]}\n")
    rows = check_files(Stack.load(f), Target(stack_file=f, repos=tmp_path / "nowhere"))
    row = next(r for r in rows if r.what == "kobo: k8s/cluster/rbac.yaml")
    assert row.status == "ok" and "read from tenishai/kobo on GitHub" in row.detail


def test_a_repo_that_is_not_there_is_not_a_forward(monkeypatch):
    """gh api prints GitHub's 404 body on stdout and --jq skips it: the check
    read that JSON as the name the repo forwards to and failed the row on the
    stranger run of 2026-12-13, where the repo had just been deleted."""
    from stack.clients import GhCLI
    gh = GhCLI.__new__(GhCLI)
    body = '{"message":"Not Found","documentation_url":"https://docs.github.com/rest/repos/repos#get-a-repository","status":"404"}'
    monkeypatch.setattr(GhCLI, "_gh", lambda self, *a, **k: body)
    assert gh.repo_resolves("tenishai/kobo-config") == ""
    monkeypatch.setattr(GhCLI, "_gh", lambda self, *a, **k: "tenishai/kobo-config-old\n")
    assert gh.repo_resolves("tenishai/kobo-config") == "tenishai/kobo-config-old"
