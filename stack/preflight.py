"""Preflight: what is missing, in the operator's own words, before a run.

Each check answers ok / warn / fail with a sentence that names the thing
and, where there is one, the fix. The UI runs under the operator's own
credentials and can grant nothing; naming the missing permission is most of
the independence battle (stack#12). The pieces are pure over the hands
(tests run them on fakes); `preflight` composes them for real and turns a
hand that cannot be opened into a fail row instead of a traceback.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from stack import envfile
from stack.clients import (
    GitHubClient,
    GojiraClient,
    KubectlCLI,
    KubectlClient,
    ToolError,
    github_for,
)
from stack.model import Stack
from stack.runs import Target, open_gojira
from stack.steps import DIGEST, ref_parts


@dataclass
class Check:
    what: str
    status: str   # ok | warn | fail
    detail: str = ""


def check_files(stack: Stack, target: Target) -> list[Check]:
    """Every file the stack file names must exist on this machine."""
    out = []
    base = target.stack_file.parent
    for app in stack.apps:
        named: list[tuple[str, Path]] = []
        for obj in (*app.configmaps.values(), *app.secrets.values()):
            for src in obj.values():
                if src.kind in ("file", "template"):
                    if "{app_pem}" in src.arg:
                        # the App's key, wherever the App card stored it (GOJIRA_GITHUB_APP_PEM)
                        pem = _app_pem_in(target.env_file)
                        if not pem:
                            out.append(Check(f"{app.name}: {src.kind}:{src.arg}", "warn",
                                             "the App's key: the App card stores its path (GOJIRA_GITHUB_APP_PEM in the "
                                             "env file); not set yet"))
                            continue
                        p = Path(src.arg.replace("{app_pem}", pem)).expanduser()
                        named.append((f"{src.kind}:{src.arg}", p if p.is_absolute() else base / p))
                        continue
                    named.append((f"{src.kind}:{src.arg}", src.path if src.path.is_absolute() else base / src.path))
        named += [(f, base / f) for f in app.base_files]
        for label, path in named:
            if path.exists():
                out.append(Check(f"{app.name}: {label}", "ok"))
            elif label.startswith(("file:", "template:")):
                # Criterion 5: a source file nobody has put there yet pauses the run for
                # a person; it is not a stop, and Check says so the same way.
                out.append(Check(f"{app.name}: {label}", "warn",
                                 f"not there yet: {path}; Install pauses for it and continues when it appears"))
            else:
                out.append(Check(f"{app.name}: {label}", "fail", f"no such file: {path}"))
        # The upstream's own files (cluster objects, k8s/base) come from a clone under
        # --repos when there is one, else from GitHub at run time: not a stop.
        for f in app.cluster_objects:
            path = target.repo_root / app.repo.split("/")[1] / f
            out.append(Check(f"{app.name}: {f}", "ok") if path.exists()
                       else Check(f"{app.name}: {f}", "ok", f"no clone under {target.repo_root}; read from {app.repo} on GitHub"))
    return out


def check_tools(stack: Stack, target: Target, which: Callable[[str], str | None] = shutil.which) -> list[Check]:
    out = []
    needed = ["kubectl", "gh"] if stack.github else ["kubectl"]   # github: false reads public files over HTTPS
    if any(a.image for a in stack.apps):
        needed.append("crane")
    for tool in needed:
        path = which(tool)
        out.append(Check(tool, "ok", path or "") if path
                   else Check(tool, "fail", f"{tool} is not on PATH"
                              + (" (brew install crane); releases are resolved and copied with it" if tool == "crane" else "")))
    return out


def _template_docs(stack: Stack, target: Target) -> list[tuple[str, dict]]:
    """(app, parsed YAML) for every config template the stack fills with the
    four things: what the app will read at boot, seen before it boots."""
    import yaml

    from stack.site import fill
    out = []
    base = target.stack_file.parent
    for app in stack.apps:
        for obj in (*app.configmaps.values(), *app.secrets.values()):
            for src in obj.values():
                if src.kind != "template":
                    continue
                path = src.path if src.path.is_absolute() else base / src.path
                if not path.exists():
                    continue
                try:
                    doc = yaml.safe_load(fill(path.read_text(), target.values)) or {}
                except (ValueError, yaml.YAMLError):
                    continue        # the four are not set yet, or not YAML: nothing to name
                if isinstance(doc, dict):
                    out.append((app.name, doc))
    return out


def _org_repos(stack: Stack, target: Target) -> list[tuple[str, str]]:
    """(app, org repo) for every app whose config template names an `org_repo`:
    the repo the app reads its org-wide config from at boot and makes on its
    first run when it is not there (kobo's <org>/kobo-config)."""
    out = []
    for app, doc in _template_docs(stack, target):
        repo = doc.get("org_repo")
        if isinstance(repo, str) and "/" in repo:
            out.append((app, repo))
    return out


def check_skills(stack: Stack, target: Target, github: GitHubClient) -> list[Check]:
    """What an assembled agent can be given: none ship with kobo. Skills live in
    <org>/<skills_repo> (made by kobo's first run) and reach the room only through
    that repo's publish workflow, which signs in to the bucket with the identity
    the template names in skills_publish_wif_provider + skills_publish_service_account.
    A stranger's template leaves both blank (the stranger run, 2026-12-01: the
    bootstrap made tenishai/kobo-skills with `workload_identity_provider:` empty;
    the catalog came up with skills=0), so the row says where skills go and that a
    merged one will not arrive until an identity is set or someone publishes by hand."""
    out = []
    for app, doc in _template_docs(stack, target):
        org, name, bucket = doc.get("github_org"), doc.get("skills_repo"), doc.get("skills_bucket")
        if not (isinstance(org, str) and isinstance(name, str) and org and name):
            continue
        repo = f"{org}/{name}"
        there = "exists" if github.repo_exists(repo) else f"{app}'s first run makes it"
        provider, account = doc.get("skills_publish_wif_provider"), doc.get("skills_publish_service_account")
        what = f"{app}: skills {repo}"
        if provider and account:
            out.append(Check(what, "ok", f"{there}; a merged skill is published to {bucket} as {account}"))
        else:
            out.append(Check(what, "warn", f"none ship with {app}; they go in {repo} ({there}), and its publish "
                                           f"workflow has no cloud identity (skills_publish_wif_provider and "
                                           f"skills_publish_service_account are blank in the template): a merged "
                                           f"skill reaches {bucket} only when one is set, or by hand from a "
                                           f"signed-in machine: `python .github/scripts/publish_skills.py "
                                           f"--bucket {bucket}` in a clone of {repo}"))
    return out


def check_sign_in(stack: Stack, target: Target) -> list[Check]:
    """How each app that has a sign-in setting will treat the people who reach it,
    read from its config template and said in words (stack#41: the installer wrote
    `allow_unauthenticated: true` and nothing on the page said so). An open room
    is the right shape for an install with no hostname — the Service is ClusterIP
    and the kubectl credential that opens the port-forward is the lock — so the row
    is `ok` and says exactly that, and what to do before the room gets a door. A
    template that would make kobo refuse to boot (no sign-in, no proxy, and no
    word that the open room is on purpose) is a `fail` here, not a crashloop
    later; a signed-in room with nobody to administer it is kobo's own ERROR at
    boot, a `warn` here."""
    out = []
    for app, doc in _template_docs(stack, target):
        if not any(k in doc for k in ("sign_in", "iap_audience", "allow_unauthenticated")):
            continue        # not an app with a sign-in setting
        sign_in: dict = doc["sign_in"] if isinstance(doc.get("sign_in"), dict) else {}
        issuer, audience = sign_in.get("issuer"), doc.get("iap_audience")
        operators = [o for o in (doc.get("operators") or []) if isinstance(o, str) and o]
        what = f"{app}: sign-in"
        if issuer or audience:
            how = f"signs people in with {issuer}" if issuer else "behind an identity proxy (iap_audience)"
            if operators:
                out.append(Check(what, "ok", f"{how}; operators: {', '.join(operators)}"))
            else:
                out.append(Check(what, "warn", f"{how}, but nobody is an operator: {app} logs an ERROR at every "
                                               f"boot, and nobody may administer the room. Name one in the "
                                               f"template's operators list"))
        elif doc.get("allow_unauthenticated") is True:
            seeded = f"; {', '.join(operators)} will be its operator the day it signs people in" if operators else ""
            out.append(Check(what, "ok", f"open on purpose: this room has no public address and no sign-in. The Open "
                                         f"button's port-forward is the only way in, and only someone who can run "
                                         f"kubectl against this cluster can open it; whoever does is treated as an "
                                         f"operator{seeded}. Before you give the room a public address, give it a "
                                         f"sign-in first (an OpenID provider, or an identity proxy in front) and drop "
                                         f"allow_unauthenticated"))
        else:
            out.append(Check(what, "fail", f"{app} will refuse to boot: the template sets no sign_in and no "
                                           f"iap_audience and does not say the open room is on purpose. Add "
                                           f"`allow_unauthenticated: true` to run it open behind your "
                                           f"port-forward, or a sign-in"))
    return out


def check_postgres(stack: Stack, target: Target) -> list[Check]:
    """The Postgres piece, before the run: who makes the server and whether it
    is there yet, then which app gets which database. Provider gcp is made by
    Install Gojira with the cluster, so until that press has written the host
    into the env file the row says so (warn, not fail: the next press is the
    fix); an install that does not make its own cluster cannot make the server
    either (fail). Provider existing names the Secret the operator writes."""
    from stack import postgres as pg

    if stack.postgres is None:
        return []
    out = []
    instance = pg.instance_name(stack.cluster.name, target.stack_file.parent)
    what, how = "postgres", pg.words_for(stack.postgres, instance)
    if stack.postgres.provider == "gcp":
        made = _terraform_cluster(target.env_file)
        host = _env_knob(target.env_file, pg.HOST_KEY)
        if made is None:
            out.append(Check(what, "fail", f"{how}. The env file does not say the install makes its own cluster "
                                           "(GOJIRA_TERRAFORM=1), and the server is made the same way; set it, or "
                                           "use provider: existing with a server of yours"))
        elif not host:
            out.append(Check(what, "warn", f"{how}; not there yet: Install Gojira makes it (a few minutes more than the "
                                           "cluster alone) and writes its address into the env file"))
        else:
            out.append(Check(what, "ok", f"{how}; answers at {host}"))
    else:
        out.append(Check(what, "ok", f"{how}; the Secret's url key is an admin address, and Install refuses until it "
                                     f"is there: `{pg.existing_hint()}`"))
    for app, db in pg.wanted(stack):
        where = app.secrets_naming(db.name)
        out.append(Check(f"{app.name}: database {db.name}", "ok" if where else "warn",
                         f"made on Install with user {db.name}; its address goes into the Secret {', '.join(where)}"
                         if where else f"made on Install, but no Secret of {app.name} reads it: add a "
                                       f"database-url:{db.name} value, or {{database_url}} in its template"))
    return out


def _env_knob(env_file: Path | None, key: str) -> str:
    if env_file is None or not env_file.exists():
        return ""
    try:
        return envfile.plain(envfile.get(env_file.read_text(), key))
    except (OSError, ValueError):
        return ""


def check_org_repos(stack: Stack, target: Target, github: GitHubClient) -> list[Check]:
    """The org config repo an app reads at boot (kobo: <org>/kobo-config). Absent,
    the app makes it on its first run. Present, the app reads it and never makes a
    fresh one: the row says what it names so another install's is told apart (the
    stranger run, 2026-11-30: an archived repo of that name from another cluster,
    renamed, still answered the old name through GitHub's forward; the room read
    it at boot and wrote its values into the new repo it then made)."""
    out = []
    for app, repo in _org_repos(stack, target):
        what = f"{app}: org config {repo}"
        answers = github.repo_resolves(repo)
        if not answers:
            out.append(Check(what, "ok", f"not there yet; {app}'s first run makes it"))
            continue
        if answers != repo:
            out.append(Check(what, "fail", f"the name forwards to {answers} (renamed): {app} clones the old name and reads "
                                           f"that file at boot. Delete {answers}, or make {repo} first"))
            continue
        try:
            import yaml
            doc = yaml.safe_load(github.read_file(repo, "org.yaml")) or {}
            names = {k: str(doc.get(k, "")) for k in ("gcp_project", "gojira_cluster")}
        except (ToolError, yaml.YAMLError):
            names = {}
        mine = {"gcp_project": target.values.get("project", ""), "gojira_cluster": target.values.get("cluster", "")}
        if names and all(names[k] == mine[k] for k in names if mine[k]):
            out.append(Check(what, "ok", f"exists and names this install ({names['gcp_project']}, {names['gojira_cluster']}); "
                                         f"{app} reads it at boot"))
        else:
            said = ", ".join(f"{k}={v or '?'}" for k, v in names.items()) or "its org.yaml could not be read"
            out.append(Check(what, "warn", f"exists already and {app} reads it at boot instead of making a fresh one; "
                                           f"it says {said}. Another install's? Edit it, or delete it so {app} makes "
                                           "one (a rename keeps forwarding the old name)"))
    return out


def check_github(stack: Stack, github: GitHubClient) -> list[Check]:
    if not stack.github:
        # the trial: nothing on GitHub is made or signed in to, so there is no
        # login, org or repo to check; each app says where it comes from
        return [Check("GitHub", "ok", "none: this install makes no repositories and needs no GitHub App; the apps' "
                                      "own files are read from their public repos")] + [
            Check(f"{a.name}: no repository", "ok", f"Gojira deploys {a.image} from the contract the installer sends")
            for a in stack.apps]
    out = []
    try:
        out.append(Check("gh login", "ok", f"logged in as {github.login()}"))
    except ToolError as exc:
        return [Check("gh login", "fail", str(exc))]
    for org in sorted({a.connected_repo.split("/")[0] for a in stack.apps if a.connected_repo}):
        why = github.org_access(org)
        out.append(Check(f"gh: {org}", "fail", why) if why else Check(f"gh: {org}", "ok", "repos visible"))
    for app in stack.apps:
        repo = app.connected_repo
        if app.from_contract:
            out.append(Check(f"{app.name}: no repository", "ok",
                             f"Gojira deploys {app.image} from the contract the installer sends"))
            continue
        if github.repo_exists(repo):
            out.append(Check(f"{app.name}: {repo}", "ok"))
        elif app.deploy_repo:
            out.append(Check(f"{app.name}: {repo}", "warn", "not created yet; Install makes it"))
        else:
            out.append(Check(f"{app.name}: {repo}", "fail", "gh cannot see this repo"))
    return out


def check_cluster(stack: Stack, kubectl: KubectlClient, gojira: GojiraClient) -> list[Check]:
    """Each app on the Gojira: its row, its pods, and what it runs against
    what the file pins. A differing pin is a warn, not a fail: Upgrade is the
    answer, and the row says so. An app with no row says so (a Gojira is there,
    this app is not on it: Install *the app*). When Gojira itself is missing,
    `preflight` says that once instead of once per app."""
    out = []
    rows = {r.name: r for r in gojira.apps()}
    for app in stack.apps:
        row = rows.get(app.name)
        if row is None:
            out.append(Check(f"{app.name}: Gojira", "warn", "not connected; Install does it"))
            continue
        if row.status == "active":
            out.append(Check(f"{app.name}: Gojira", "ok", "active"))
        elif row.status == "awaiting_pr":
            out.append(Check(f"{app.name}: Gojira", "warn", f"waiting on a setup PR: {row.setup_pr_url}"))
        else:
            out.append(Check(f"{app.name}: Gojira", "fail", f"status {row.status}; see the app's page on Gojira"))
        ready, total = kubectl.pods_ready(app.namespace)
        if not total:
            out.append(Check(f"{app.name}: pods", "warn", f"none in namespace {app.namespace}"))
        else:
            out.append(Check(f"{app.name}: pods", "ok" if ready == total else "warn", f"{ready}/{total} ready"))
        running = kubectl.deployed_image(app.namespace, app.name)
        if not running:
            continue
        _, _, pinned = ref_parts(app.image)
        got = (DIGEST.search(running) or [None, ""])[1]
        if pinned and got and pinned != got:
            out.append(Check(f"{app.name}: image", "warn",
                             f"runs {got[:19]}…, the file pins {pinned[:19]}…; Upgrade lands it, and so "
                             "does the next Install press (a press on Gojira's page is undone by it)"))
        elif pinned:
            out.append(Check(f"{app.name}: image", "ok", f"runs the pinned {pinned[:19]}…"))
        elif app.releases and not app.pinned:
            out.append(Check(f"{app.name}: image", "ok",
                             f"runs {_short(running)}; the file carries no version, the pin is the deploy "
                             f"repo's, and Gojira's page lists what is newer at {app.releases}"))
        else:
            out.append(Check(f"{app.name}: image", "ok", f"runs {_short(running)}"))
    return out


def _short(image: str) -> str:
    """`…/apps/kobo:v1@sha256:<64>` as `kobo:v1@sha256:<12>…`: the registry path
    is the install's own and the digest is a receipt, not reading matter."""
    head, _, digest = image.partition("@")
    return head.split("/")[-1] + (f"@{digest[:19]}…" if digest else "")


def _terraform_cluster(env_file: Path | None) -> dict[str, str] | None:
    """What the env file says terraform makes (PROJECT/REGION/CLUSTER) when it
    says GOJIRA_TERRAFORM=1 and names a CLUSTER; else None. The page's
    no-cluster-yet reading, for the Check row."""
    if env_file is None or not env_file.exists():
        return None
    try:
        text = env_file.read_text()
    except (OSError, ValueError):
        return None
    vals = {k: envfile.plain(envfile.get(text, k)) for k in ("PROJECT", "REGION", "CLUSTER", "GOJIRA_TERRAFORM")}
    return vals if vals["GOJIRA_TERRAFORM"] == "1" and vals["CLUSTER"] else None


def _app_pem_in(env_file: Path | None) -> str:
    """The App's key path the env file holds (GOJIRA_GITHUB_APP_PEM), "" when none."""
    if env_file is None or not env_file.exists():
        return ""
    try:
        return envfile.plain(envfile.get(env_file.read_text(), "GOJIRA_GITHUB_APP_PEM"))
    except (OSError, ValueError):
        return ""


def preflight(stack: Stack, target: Target, which: Callable[[str], str | None] = shutil.which) -> list[Check]:
    out = (check_tools(stack, target, which) + check_files(stack, target) + check_sign_in(stack, target)
           + check_postgres(stack, target))
    try:
        gh = github_for(stack, target.env)
        out += check_github(stack, gh)
        out += check_org_repos(stack, target, gh)
        out += check_skills(stack, target, gh)
    except ToolError as exc:
        out.append(Check("gh login", "fail", str(exc)))
    # The cluster row: a missing namespace is a different case from an unreadable
    # context. List the namespaces first — a cluster that cannot be read at all
    # (a stranger's context, a dead server) returns None and stays a fail; a
    # reachable cluster with no Gojira namespace is a plain word (warn) and the app
    # reachable cluster with no Gojira namespace is a plain word (warn), said once
    # rather than once per app: what is missing is Gojira, not the apps.
    # `open_gojira` keeps raising for `perform`, the real install path.
    try:
        kubectl = KubectlCLI(stack.gojira.kube_context, env=target.env)
        listed = kubectl.namespaces()
    except ToolError:
        listed = None
    if listed is None and (made := _terraform_cluster(target.env_file)) is not None:
        # no cluster yet: Install Gojira makes it; the rows say so in plain words
        out.append(Check("Gojira", "warn", f"no cluster yet: Install Gojira makes {made['CLUSTER']} in "
                                           f"{made['PROJECT'] or '<project>'} ({made['REGION'] or '<region>'}); "
                                           "the apps are checked once it's there"))
        return out
    if listed is not None and stack.gojira.namespace not in listed:
        out.append(Check("Gojira", "warn", "no Gojira on this cluster yet; Install Gojira puts it there, "
                                           "and the apps are checked once it's there"))
        return out
    try:
        kubectl, gojira = open_gojira(stack, target, say=lambda _: None)
    except ToolError as exc:
        out.append(Check("Gojira", "fail", str(exc)))
        return out
    try:
        out.append(Check("Gojira", "ok", f"context {kubectl.current_context()}, {gojira.url}"))
        out += check_cluster(stack, kubectl, gojira)
    finally:
        gojira.close()
    return out
