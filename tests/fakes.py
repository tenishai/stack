"""Fakes for the four hands, shaped like what the dogfood answered on 2026-10-08."""

from __future__ import annotations

import os

from stack.clients import AppRow, ToolError, pods_summary


class FakeGojira:
    def __init__(self, apps: list[AppRow] | None = None, clusters: list[dict] | None = None,
                 version: str = "v1.3.1", upgrade: bool = True):
        # upgrade=False: a Gojira before gojira#178, with no image upgrade route
        self.upgrade_supported = upgrade
        self.upgrade_error: ToolError | None = None
        self.connected: dict[str, str] = {}   # app name -> repo it was connected with
        self._apps = {a.id: a for a in (apps or [])}
        self._clusters = clusters or []
        self.version = version
        self.url = ""
        self.calls: list[str] = []
        # what a fresh connect comes back as, by app name (default awaiting_pr with a PR)
        self.connect_outcome: dict[str, tuple[str, str]] = {}
        self.sync_outcome: dict[int, str] = {}
        self.provision_outcomes: dict[int, list[str]] = {}

    def api_token(self) -> str:
        return "tok-123"

    def health(self):
        # the /healthz shape Gojira serves: {"ok": true, "version": ...}
        return {"ok": True, "version": self.version}

    def close(self):
        self.calls.append("close")

    def clusters(self):
        return list(self._clusters)

    def register_cluster(self, name, gcp_project, location, gke_cluster, ar_repo):
        self.calls.append(f"register:{name}")
        self._clusters.append({"name": name, "gcp_project": gcp_project, "location": location,
                               "gke_cluster": gke_cluster, "ar_repo": ar_repo})

    def apps(self):
        return list(self._apps.values())

    def app(self, app_id):
        return self._apps[app_id]

    def connect(self, name, repo, workload_class, environment, namespace, auto_merge):
        self.connected[name] = repo
        self.calls.append(f"connect:{name}:auto={auto_merge}")
        status, url = self.connect_outcome.get(name, ("awaiting_pr", f"https://github.com/{repo}/pull/1"))
        row = AppRow(id=len(self._apps) + 1, name=name, status=status, setup_pr_url=url)
        self._apps[row.id] = row
        return row

    def provision(self, app_id):
        self.calls.append(f"provision:{app_id}")
        outcomes = self.provision_outcomes.get(app_id, [])
        self._apps[app_id].status = outcomes.pop(0) if outcomes else "active"

    def sync(self, app_id):
        self.calls.append(f"sync:{app_id}")
        self._apps[app_id].status = self.sync_outcome.get(app_id, "active")
        return self._apps[app_id]

    # apps without a repository (gojira#198): name -> (contract, base_files)
    def connect_contract(self, name, contract, base_files, environment, namespace):
        self.calls.append(f"connect_contract:{name}")
        if not getattr(self, "contracts_supported", True):
            raise ToolError(f"connect {name}: this Gojira predates apps without a repository (v1.8.1)")
        self.contracts = getattr(self, "contracts", {})
        row = AppRow(id=len(self._apps) + 1, name=name, status=self.connect_outcome.get(name, ("active", ""))[0])
        self._apps[row.id] = row
        self.contracts[row.id] = (contract, dict(base_files))
        return row

    def contract_of(self, app_id):
        return getattr(self, "contracts", {}).get(app_id, ("", {}))

    def set_contract(self, app_id, contract, base_files):
        self.calls.append(f"set_contract:{app_id}")
        self.contracts[app_id] = (contract, dict(base_files))
        outcomes = self.provision_outcomes.get(app_id, [])
        self._apps[app_id].status = outcomes.pop(0) if outcomes else "active"

    def upgrade(self, app_id, image):
        self.calls.append(f"upgrade:{app_id}:{image}")
        if app_id in getattr(self, "contracts", {}):
            import re as _re
            c, b = self.contracts[app_id]
            self.contracts[app_id] = (_re.sub(r"(?m)^image:.*$", f"image: {image}", c, count=1), b)
        if not self.upgrade_supported:
            from stack.clients import UpgradeUnsupported
            raise UpgradeUnsupported("no image upgrade route")
        if self.upgrade_error is not None:
            raise self.upgrade_error
        self._apps[app_id].status = "active"
        return self._apps[app_id]


class FakeKubectl:
    def __init__(self, ready: dict[str, tuple[int, int]] | None = None, log_code: str = "ABC123",
                 images: dict[str, str] | None = None):
        self.ns_set: set[str] = set()
        self.secrets: dict[tuple[str, str], dict[str, str]] = {}
        self.configmaps: dict[tuple[str, str], dict[str, str]] = {}
        self.applied: list[str] = []
        self.ready = ready or {}
        self.images: dict[str, str] = images or {}   # ns -> what the deployment runs
        self.image_polls: dict[str, int] = {}       # ns -> how many polls have read it
        self.image_script: dict[str, list[str]] = {}   # ns -> the deployed image, per poll
        self.image_hooks: dict[str, list] = {}        # ns -> fns called after each image read
        self.pods_script: dict[str, list[list[tuple[bool, str, list[bool]]]]] = {}   # ns -> pods per poll
        self.pods_polls: dict[str, int] = {}
        self.log_code = log_code
        self.code_after_restart = "FRESH1"
        self.calls: list[str] = []
        self.exec_output = "org-config repo: done\nskills bucket: done\n"
        self.exec_fail: str | None = None   # set: every exec raises ToolError with this text
        self.exec_script: list[str] = []    # answers in order, before exec_output stands in
        self.crds: set[str] = set()         # the kinds the cluster serves, as `<plural>.<group>`
        self.unreachable = False            # set: the cluster does not answer

    def current_context(self):
        return "fake-context"

    def list_contexts(self):
        return list(getattr(self, "contexts", ["fake-context"]))

    def namespace_exists(self, ns):
        return ns in self.ns_set

    def namespaces(self):
        # the fake cluster is reachable unless a test says otherwise (unreachable)
        return None if self.unreachable else sorted(self.ns_set)

    def secret_exists(self, ns, name):
        return (ns, name) in self.secrets

    def secret_value(self, ns, name, key):
        return self.secrets[(ns, name)][key]

    def apply_secret(self, ns, name, data):
        self.calls.append(f"secret:{ns}/{name}")
        self.secrets[(ns, name)] = dict(data)

    def ensure_namespace(self, ns):
        self.calls.append(f"ns:{ns}")
        self.ns_set.add(ns)

    def configmap_exists(self, ns, name):
        return (ns, name) in self.configmaps

    def configmap_value(self, ns, name, key):
        return self.configmaps.get((ns, name), {}).get(key, "")

    def apply_configmap(self, ns, name, data):
        self.calls.append(f"configmap:{ns}/{name}")
        self.configmaps[(ns, name)] = dict(data)

    def apply_file(self, path):
        self.applied.append(path)
        if os.path.isdir(path):
            # a folder of objects (the tool gateway's): in `calls` too, so a test
            # reads its place among the other calls
            self.calls.append(f"apply:{path}")
            return "\n".join(f"object/{f} created" for f in sorted(os.listdir(path)))
        return "clusterrole.rbac.authorization.k8s.io/x created"

    def delete_file(self, path):
        if self.unreachable:
            raise ToolError("kubectl delete -f failed: Unable to connect to the server")
        self.calls.append(f"delete:{path}")
        return ""

    def crd_exists(self, name):
        return name in self.crds

    def pods_ready(self, ns, image=""):
        """`pods_script[ns]`: per poll, the namespace's pods as (deleting, image,
        [ready flags]) rows, counted by the real `pods_summary` so a test sees
        what the installer would; else the flat `ready` tuple."""
        if ns in self.pods_script:
            i = self.pods_polls.get(ns, 0)
            self.pods_polls[ns] = i + 1
            seq = self.pods_script[ns]
            return pods_summary(seq[min(i, len(seq) - 1)], image)
        return self.ready.get(ns, (1, 1))

    def deployed_image(self, ns, deploy):
        if ns in self.image_script:
            i = self.image_polls.get(ns, 0)
            self.image_polls[ns] = i + 1
            seq = self.image_script[ns]
            out = seq[min(i, len(seq) - 1)]
            for hook in self.image_hooks.get(ns, []):
                hook(i)
            return out
        return self.images.get(ns, "")

    def logs_grep(self, ns, deploy, pattern, since="10m"):
        return self.log_code

    def restart(self, ns, deploy):
        self.calls.append(f"restart:{ns}/{deploy}")
        self.log_code = self.code_after_restart

    def exec(self, ns, deploy, args):
        self.calls.append(f"exec:{ns}/{deploy}:{' '.join(args)}")
        if self.exec_fail:
            raise ToolError(self.exec_fail)
        if self.exec_script:
            return self.exec_script.pop(0)
        return self.exec_output

    def port_forward(self, ns, target, local, remote):
        raise AssertionError("fakes never port-forward")


class FakeGitHub:
    def __init__(self, states: dict[str, str] | None = None, runs: dict[str, tuple[str, str]] | None = None,
                 repos: dict[str, dict[str, str]] | None = None):
        self.states = states or {}
        self.runs = runs or {}
        self.outcomes: dict[str, list[str]] = {}
        self.calls: list[str] = []
        self.repos: dict[str, dict[str, str]] = repos if repos is not None else {}   # repo -> path -> content
        # what a freshly opened pin PR's state reads as; "merged" lands its files
        self.open_pr_state = "merged"
        self.pr_files: dict[str, dict[str, str]] = {}
        self.user = "tester"                  # "" = not logged in
        self.user_orgs: list[str] = []        # what orgs() offers the four-things pick
        self.forwards: dict[str, str] = {}    # old name -> renamed repo GitHub forwards it to
        self.org_denied: dict[str, str] = {}  # org -> why gh cannot see it
        self.refuse_merges = 0                # merge_pr: rule refusals before one succeeds
        self.merge_error: ToolError | None = None
        self.installations: dict[str, str] = {}   # org -> installation id; empty = installed everywhere as "1"

    def login(self):
        if not self.user:
            raise ToolError("gh is not logged in (gh auth login)")
        return self.user

    def org_access(self, org):
        return self.org_denied.get(org, "")

    def orgs(self):
        return list(self.user_orgs)

    def repo_exists(self, repo):
        return repo in self.repos

    def repo_resolves(self, repo):
        return repo if repo in self.repos else self.forwards.get(repo, "")

    def create_repo(self, repo):
        self.calls.append(f"create:{repo}")
        self.repos[repo] = {}

    def push_files(self, repo, files, message):
        current = self.repos[repo]
        changed = sum(1 for k, v in files.items() if current.get(k) != v)
        if changed:
            self.calls.append(f"push:{repo}:{changed}")
            current.update(files)
        return changed

    def read_file(self, repo, path):
        try:
            return self.repos[repo][path]
        except KeyError:
            raise ToolError(f"{repo}: no {path}") from None

    def list_dir(self, repo, path):
        prefix = path.rstrip("/") + "/"
        names = [p[len(prefix):] for p in self.repos.get(repo, {}) if p.startswith(prefix) and "/" not in p[len(prefix):]]
        if not names:
            raise ToolError(f"{repo}: no {path}")
        return sorted(names)

    def open_pr(self, repo, files, title, body, branch):
        url = f"https://github.com/{repo}/pull/{100 + len(self.pr_files)}"
        self.calls.append(f"open_pr:{repo}:{branch}")
        self.pr_files[url] = dict(files)
        self.states[url] = self.open_pr_state
        if self.open_pr_state == "merged":
            self.repos[repo].update(files)
        return url

    def pr_state(self, pr_url):
        return self.states.get(pr_url, "open")

    def merge_pr(self, pr_url):
        if self.refuse_merges > 0:   # tests: GitHub's rules say no, this many times
            self.refuse_merges -= 1
            self.calls.append(f"merge-refused:{pr_url}")
            raise ToolError("GraphQL: Repository rule violations found\n\nAt least 1 approving review "
                            "is required by reviewers with write access. (mergePullRequest)")
        if self.merge_error is not None:  # tests: the call itself fails
            raise self.merge_error
        self.calls.append(f"merge:{pr_url}")
        self.states[pr_url] = "merged"

    def dispatch(self, repo, workflow):
        self.calls.append(f"dispatch:{repo}:{workflow}")
        # the outcome of each dispatch, in order; default success
        outcomes = self.outcomes.get(repo, [])
        self.runs[repo] = ("completed", outcomes.pop(0) if outcomes else "success")

    def last_run(self, repo, workflow):
        return self.runs.get(repo, ("completed", "success"))

    def leave_pending(self, repo: str, conclusion: str = "") -> None:
        """Tests: pin the repo's latest run as in flight (a run that never
        settles; the steps' polls are what observe it)."""
        self.runs[repo] = ("in_progress", conclusion)

    def complete(self, repo: str, conclusion: str = "success") -> None:
        self.runs[repo] = ("completed", conclusion)

    def fail_next(self, repo: str) -> None:
        """Tests: the next dispatch on this repo completes without success."""
        self.outcomes.setdefault(repo, []).append("failure")

    # --- Slice 4 (criterion 3): the two GitHub App card checks ---
    # The handler drives these through the client; tests pin their outcomes here
    # and read self.calls to prove the right methods ran, in order.

    def app_identity(self, app_id, pem_path):
        self.calls.append(f"app_identity:{app_id}")
        # default: a working App (returns the id). Tests set identity_fail to a
        # sentence to force a named failure (a) or (b).
        if getattr(self, "identity_fail", None):
            raise ToolError(self.identity_fail)
        return app_id

    def installation_id(self, app_id, pem_path, org):
        self.calls.append(f"installation_id:{app_id}:{org}")
        if not self.installations:
            return "1"
        try:
            return self.installations[org.lower()]
        except KeyError:
            raise ToolError(f"the App is not installed on {org}: install it there (all repositories) and press again") from None

    def installation_covers(self, app_id, pem_path, repos):
        self.calls.append(f"covers:{','.join(repos)}")
        # default: covers everything. Tests set covers_fail to a sentence to force
        # a named (c) failure.
        if getattr(self, "covers_fail", None):
            raise ToolError(self.covers_fail)
        return True


class FakeCrane:
    def __init__(self, digests: dict[str, str] | None = None, calls: list[str] | None = None):
        self.digests = digests or {}   # ref -> digest
        self.copied: list[tuple[str, str]] = []
        self.calls = calls             # a list a test shares with another fake, for the order across both
        self.tags_by: dict[str, list[str]] = {}   # repo -> what `crane ls` prints

    def tags(self, repo):
        if repo not in self.tags_by:
            raise ToolError(f"{repo}: NAME_UNKNOWN")
        return list(self.tags_by[repo])

    def digest(self, ref):
        if ref not in self.digests:
            raise ToolError(f"{ref}: manifest unknown")
        return self.digests[ref]

    def copy(self, src, dst):
        if src not in self.digests:
            raise ToolError(f"{src}: manifest unknown")
        self.copied.append((src, dst))
        if self.calls is not None:
            self.calls.append(f"crane copy:{src}:{dst}")
        self.digests[dst] = self.digests[src]


class FakeHelm:
    """helm as the tool gateway step sees it: the releases that exist, by
    (namespace, release), and every call in order. `calls` may be a list a
    test shares with another fake, to read the order across both. The values
    file is read while the call runs, since the installer removes it after."""

    def __init__(self, calls: list[str] | None = None):
        self.calls: list[str] = calls if calls is not None else []
        self.releases: dict[tuple[str, str], dict[str, str]] = {}
        self.values_seen: dict[str, str] = {}      # release -> the text of the values file it was given
        self.values_paths: dict[str, str] = {}     # release -> where that file was
        self.fail: str | None = None                # set: every call raises ToolError with this text

    def upgrade_install(self, release, chart, version, namespace, values_file=None):
        if self.fail:
            raise ToolError(self.fail)
        self.calls.append(f"helm upgrade:{release}:{chart}:{version}:{namespace}:"
                          + ("values" if values_file else "no values"))
        if values_file:
            self.values_paths[release] = values_file
            with open(values_file) as fh:
                self.values_seen[release] = fh.read()
        self.releases[(namespace, release)] = {"chart": chart, "version": version}

    def uninstall(self, release, namespace):
        if self.fail:
            raise ToolError(self.fail)
        self.calls.append(f"helm uninstall:{release}:{namespace}")
        return self.releases.pop((namespace, release), None) is not None


class FakeCabal:
    def __init__(self, expired: set[str] | None = None):
        self.logged_in: str | None = None
        self.minted: list[tuple[str, str, int]] = []
        self.expired = expired or set()

    def login(self, code):
        if len(code) != 6:
            raise ToolError("bad code")
        if code in self.expired:
            raise ToolError("cabal login failed: code expired")
        self.logged_in = code

    def mint(self, sub, scope, ttl_days):
        if scope == "operator":
            raise ToolError("cabal mint failed: mint-service doesn't mint operator tokens; use bootstrap or POST /auth/renew")
        self.minted.append((sub, scope, ttl_days))
        return f"h.{sub.replace(':', '-')}-{scope}.s"

    def operator_token(self):
        if not self.logged_in:
            raise ToolError("cabal: not logged in (the bootstrap code was never traded)")
        return f"h.operator-{self.logged_in}.s"


class FakeGcloud:
    """gcloud as the profile's env-file page sees it: the account, and the
    projects the operator can see, as (projectId, display name) pairs."""

    def __init__(self, account: str = "me@example.com",
                 projects: list[dict[str, str]] | None = None, accounts: list[str] | None = None,
                 images: list[str] | None = None, buckets: set[str] | None = None):
        self._account = account
        self._projects = projects or []
        self._accounts = [account] if accounts is None else list(accounts)
        self.images: list[str] = list(images or [])       # package paths in the registries
        self.buckets: set[str] = set(buckets or set())
        self.deleted: list[str] = []                        # "image <path>" / "bucket <name>", in order

    def artifact_images(self, registry: str) -> list[str]:
        prefix = registry.rstrip("/") + "/"
        return sorted(i for i in self.images if i.startswith(prefix))

    def delete_artifact_image(self, image: str) -> None:
        self.images = [i for i in self.images if i != image]
        self.deleted.append(f"image {image}")

    def delete_bucket(self, name: str) -> bool:
        if name not in self.buckets:
            return False
        self.buckets.discard(name)
        self.deleted.append(f"bucket {name}")
        return True

    def account(self) -> str:
        return self._account

    def accounts(self) -> list[str]:
        return list(self._accounts)

    def projects(self) -> list[dict[str, str]]:
        return list(self._projects)
