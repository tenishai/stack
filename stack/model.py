"""The stack file: what an install of the tenish stack consists of.

One YAML file describes everything a person did by hand to bring the stack up
on a Gojira (2026-10-08, ~25 touches across two people): the apps in the
order they must come up, the cluster objects an operator applies once, the
ConfigMaps, and the Secrets, each value named by where it comes from rather
than written down. The installer reads this and does the touches; the person
keeps the merges.

Value sources are the whole vocabulary for a Secret or ConfigMap value:

    file:<path>                  the bytes of a file on the operator's machine
    generate:<n>                 n random bytes, base64, made once and kept in a
                                 600 file next to the stack file so a rerun reuses it
    gojira-token                 the install's own API token (kobo needs it)
    template:<path>              a file with {gojira_token} filled in
    cabal-token:<sub>:<scope>    a long-lived service JWT minted on the cabal this
                                 stack just brought up (liminal, kobo)
    literal:<text>               the text itself; for names, never for secrets

Nothing here is a secret: the file names where values live, not what they are.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# The name the tool gateway piece answers to where apps are named
# (`stack install <file> tool-gateway`). No app may carry it.
TOOL_GATEWAY = "tool-gateway"

DNS_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
SOURCE = re.compile(r"^(file|generate|template|cabal-token|literal):(.+)$|^gojira-token$")


def _image_parts(image: str) -> tuple[str, str, str]:
    """`repo[:tag][@sha256:…]` as (repo, tag, digest), empties allowed."""
    head, _, digest = image.partition("@")
    if ":" in head.split("/")[-1]:
        repo, _, tag = head.rpartition(":")
        return repo, tag, digest
    return head, "", digest


class Source(BaseModel):
    """One value, by origin. Parsed from the `kind:arg` string in the file."""

    kind: Literal["file", "generate", "gojira-token", "template", "cabal-token", "literal"]
    arg: str = ""
    @classmethod
    def parse(cls, text: str) -> Source:
        m = SOURCE.match(text)
        if not m:
            raise ValueError(
                f"{text!r} is not a value source (file:, generate:, gojira-token, "
                "template:, cabal-token:<sub>:<scope>, literal:)"
            )
        if text == "gojira-token":
            return cls(kind="gojira-token")
        kind = cast("Literal['file', 'generate', 'template', 'cabal-token', 'literal']", m.group(1))
        arg = m.group(2)
        if kind == "generate" and not re.fullmatch(r"\d+(:[a-z0-9-]+)?", arg):
            raise ValueError(f"generate: takes a byte count, optionally :<name> to share the value, got {arg!r}")
        if kind == "cabal-token" and ":" not in arg:
            raise ValueError(f"cabal-token takes <sub>:<scope> (e.g. service:kobo:operator), got {arg!r}")
        return cls(kind=kind, arg=arg)

    @property
    def path(self) -> Path:
        """`~` expanded; a relative path is resolved against the stack file's
        directory by the installer, so a stack file can travel with its files."""
        return Path(self.arg).expanduser()

    # generate:<n>[:<name>] — a named value is shared by every source that
    # names it (litellm and cabal must hold the same LITELLM_MASTER_KEY).
    @property
    def gen_bytes(self) -> int:
        return int(self.arg.split(":", 1)[0])

    @property
    def gen_name(self) -> str:
        return self.arg.split(":", 1)[1] if ":" in self.arg else ""

    # cabal-token:<sub>:<scope> — the sub itself holds a colon (service:kobo),
    # so the scope is the last segment.
    @property
    def cabal_sub(self) -> str:
        return self.arg.rsplit(":", 1)[0]

    @property
    def cabal_scope(self) -> str:
        return self.arg.rsplit(":", 1)[1]


class Setup(BaseModel):
    """What an app needs done once its pods are ready, from inside the pod:
    a command `kubectl exec` runs in its deployment, and whether the deployment
    is restarted after it. kobo's bootstrap makes its buckets and skills repo
    and seeds the personas, and the room restarts after it. The command must be
    idempotent: the
    installer runs it on a fresh install and again whenever the app is asked
    for by name."""

    run: str
    restart: bool = False

    @field_validator("run")
    @classmethod
    def _a_command(cls, v: str) -> str:
        # whitespace splits to no command at all, and `kubectl exec deploy/x --`
        # with nothing after it would run the container's own entrypoint
        if not shlex.split(v):
            raise ValueError("setup.run must be a command, not empty")
        return v.strip()


class SeedAgent(BaseModel):
    """An agent the install makes through the room's own Create once the room
    is up, the way a person would (`agents:` on the kobo app), so the install
    ends with someone to talk to. The room composes it and hands it to the
    deploy platform itself; the installer only asks and waits. `persona` is a
    persona id from the room's catalog; `model` empty is the room's default."""

    name: str = Field(pattern=DNS_LABEL.pattern)
    persona: str = Field(min_length=1)
    model: str = ""


class App(BaseModel):
    """One app of the stack, in the order it must come up."""

    name: str = Field(pattern=DNS_LABEL.pattern)
    repo: str = Field(pattern=r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
    workload_class: str = "gateway"
    namespace: str = ""  # default: the app's name
    environment: str = "dev"
    # Cluster-scoped objects an operator applies once, relative to the repo
    # root (a ClusterRole Gojira then binds through `cluster_roles`).
    cluster_objects: list[str] = []
    # ConfigMaps in the app's namespace: name -> key -> source.
    configmaps: dict[str, dict[str, Source]] = {}
    # Secrets in the app's namespace: name -> key -> source.
    secrets: dict[str, dict[str, Source]] = {}
    # Secrets whose values come from this app once it is up (cabal mints
    # tokens): resolved after the app is running, not before.
    bootstrap: Literal["", "cabal"] = ""
    # A first install of a repo the operator owns may let the installer
    # merge the setup PR. Off by default: the PR is the review.
    auto_merge_setup_pr: bool = False
    # Deploy a published image from a repo of the operator's own (gojira#108):
    # `repo` stays the upstream, whose k8s/base and cluster objects are read
    # from the clone under --repos; `deploy_repo` (org/name) is created if
    # missing, given a gojira.yaml naming `image`, and connected in its place.
    # `contract` keys are merged last into that gojira.yaml (env, identity,
    # ...): the install's facts, which the upstream's contract cannot know. A
    # key set to null removes the upstream's key (steps.merge_contract).
    #
    # `image:` without `deploy_repo:` (gojira#198, Gojira v1.8.1 and later):
    # no repository at all. The installer sends Gojira the contract it would
    # have written into a deploy repo, and the upstream's own k8s/base files
    # beside it; Gojira stores them, copies the image and applies it. No
    # repo, no setup PR, no Actions run.
    image: str = ""
    deploy_repo: str = Field(default="", pattern=r"^$|^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
    contract: dict = {}
    # Where this app's releases are published: a repo ref with no tag
    # (ghcr.io/example/app). The stack file carries no version: Install resolves
    # the newest version tag there (or `version:`), copies it into the install
    # registry when `image:` is another repo, and writes the pin into the deploy
    # repo once; from then on the pin is Gojira's (its app page lists the
    # releases above the running one, `releases:` in the contract, and a press
    # there upgrades). A later Install press keeps the pin it finds there.
    # `source_image:` is the old name for this key.
    releases: str = ""
    # A release to pin on purpose: a tag at `releases:`. Empty means the newest
    # version tag there on a fresh deploy repo, and whatever the deploy repo
    # pins on a rerun. A tag on `image:` (the old shape) reads as this.
    version: str = ""
    # Files of the install's own (relative to the stack file) that go into the
    # deploy repo's k8s/base beside the upstream's, listed in its kustomization
    # so Gojira keeps them: an ExternalSecret naming this install's vault path,
    # say. The upstream can't know them; a later install must not drop them.
    base_files: list[str] = []
    # Once the pods are ready: a command run in the pod, then a restart (see Setup).
    setup: Setup | None = None
    # After setup: agents made through the app's own API from inside its pod
    # (the room, kobo), each waited for until it runs (see SeedAgent).
    agents: list[SeedAgent] = []
    # Where that API answers inside the pod.
    api_in_pod: str = "http://127.0.0.1:8080"
    # What the operator opens when the install is done: `<local>:<service port>`
    # of the app's Service (named after the app), reached through a port-forward
    # the page or the printed command opens. "8090:80" is http://localhost:8090.
    door: str = Field(default="", pattern=r"^$|^\d{1,5}:\d{1,5}$")

    @model_validator(mode="before")
    @classmethod
    def _old_names(cls, data):
        if isinstance(data, dict) and data.get("source_image"):
            if data.get("releases") and data["releases"] != data["source_image"]:
                raise ValueError(f"{data.get('name', '?')}: source_image: is the old name of releases:; "
                                 "the two disagree, keep releases:")
            data = {**data, "releases": data["source_image"]}
            data.pop("source_image")
        return data

    @field_validator("configmaps", "secrets", mode="before")
    @classmethod
    def _parse_sources(cls, v):
        out = {}
        for obj, keys in (v or {}).items():
            out[obj] = {k: Source.parse(s) if isinstance(s, str) else s for k, s in (keys or {}).items()}
        return out

    @model_validator(mode="after")
    def _defaults(self):
        if not self.namespace:
            self.namespace = self.name
        if self.deploy_repo and not self.image:
            raise ValueError(f"{self.name}: deploy_repo needs image: (the published image the deploy repo names)")
        if self.contract and not self.image:
            raise ValueError(f"{self.name}: contract: is for an image app the installer writes the contract of; "
                             f"edit {self.repo}'s gojira.yaml instead")
        if self.releases and not self.image:
            raise ValueError(f"{self.name}: releases: is for an image app (set image:)")
        if self.version and not self.releases:
            raise ValueError(f"{self.name}: version: is a tag at releases:, and the app names no releases:")
        if self.base_files and not self.image:
            raise ValueError(f"{self.name}: base_files: go beside the contract of an image app; "
                             f"add them to {self.repo}'s k8s/base instead")
        names = [Path(f).name for f in self.base_files]
        if len(names) != len(set(names)):
            raise ValueError(f"{self.name}: base_files: two files share a name: {names}")
        if self.releases and ("@" in self.releases or ":" in self.releases.split("/")[-1]):
            raise ValueError(f"{self.name}: releases: is a repo ref with no tag or digest; "
                             "pin a release with version:")
        # the old shape, a tag on image:, is a pin on purpose: it reads as version:
        _, tag, digest = _image_parts(self.image)
        if tag and not self.version:
            self.version = tag
        if self.image and not self.releases and not tag and not digest:
            raise ValueError(f"{self.name}: image: {self.image} has no tag and the app names no releases: "
                             "to resolve one from")
        return self

    @property
    def source_image(self) -> str:
        """The old name of `releases:`."""
        return self.releases

    @property
    def pinned(self) -> bool:
        """The stack file says which release: `version:`, or a tag or digest on
        `image:`. Unpinned, the deploy repo's own pin is the one that counts."""
        _, _, digest = _image_parts(self.image)
        return bool(self.version or digest)

    @property
    def carries_version(self) -> bool:
        """`image:` itself carries a tag or digest (the shape before releases:)."""
        _, tag, digest = _image_parts(self.image)
        return bool(tag or digest)

    @property
    def from_contract(self) -> bool:
        """Deployed by Gojira from a contract, with no repository (gojira#198)."""
        return bool(self.image and not self.deploy_repo)

    @property
    def connected_repo(self) -> str:
        """The repo Gojira connects: the deploy repo when there is one; ""
        for an app deployed from a contract, which has none."""
        if self.from_contract:
            return ""
        return self.deploy_repo or self.repo

    def needs_cabal(self) -> bool:
        return any(s.kind == "cabal-token" for keys in self.secrets.values() for s in keys.values())

    @property
    def door_ports(self) -> tuple[int, int]:
        """(local, remote) of `door:`, or (0, 0) when the app has none."""
        if not self.door:
            return 0, 0
        local, remote = self.door.split(":")
        return int(local), int(remote)


class Cluster(BaseModel):
    name: str
    gcp_project: str
    location: str
    gke_cluster: str = ""  # default: the registered name
    ar_repo: str = ""      # default: <location>-docker.pkg.dev/<project>/apps

    @model_validator(mode="after")
    def _defaults(self):
        if not self.gke_cluster:
            self.gke_cluster = self.name
        if not self.ar_repo:
            self.ar_repo = f"{self.location}-docker.pkg.dev/{self.gcp_project}/apps"
        return self


class Gojira(BaseModel):
    """How to reach the Gojira this stack installs onto."""

    namespace: str = "gojira"
    # A URL the installer can reach directly; empty means port-forward the
    # Service in `namespace` on the current kubectl context.
    url: str = ""
    kube_context: str = ""
    # The Gojira release Install Gojira installs: a tag of tenishai/gojira,
    # fetched once into ~/.cache/stack/gojira/<version> on the machine that
    # presses. Empty = the profile's own checkout (gojira_repo) or the gojira
    # clone under its repos dir, as before.
    version: str = ""


def _only_keys(cls: type[BaseModel], data: object, where: str) -> object:
    """A key the block does not know is an error that names it and the keys
    there are. Read without this, a typo was a setting left out in silence."""
    if not isinstance(data, dict):
        return data
    known = {f.alias or name for name, f in cls.model_fields.items()}
    unknown = sorted(str(k) for k in data if k not in known and k not in cls.model_fields)
    if unknown:
        raise ValueError(f"{where} has no key {', '.join(unknown)}; its keys are {', '.join(sorted(known))}")
    return data


class GatewayImage(BaseModel):
    """One image of the tool gateway: where it is published, by digest, and
    the name and tag it gets in the install's registry (`cluster.ar_repo`)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    source: str = Field(alias="from")
    to: str

    @model_validator(mode="before")
    @classmethod
    def _keys(cls, data):
        return _only_keys(cls, data, "tool_gateway.images")

    @field_validator("source")
    @classmethod
    def _by_digest(cls, v: str) -> str:
        if not re.search(r"@sha256:[0-9a-f]{64}$", v):
            raise ValueError(f"from: {v} names no digest; write the image as <repo>@sha256:<digest>, "
                             "so the copy is the bytes the file names")
        return v

    @field_validator("to")
    @classmethod
    def _name_and_tag(cls, v: str) -> str:
        name, _, tag = v.partition(":")
        if "@" in v or "/" in v or not name or not tag or ":" in tag:
            raise ValueError(f"to: {v} must be a name and a tag (agentgateway:v1.8.1) with no registry and no "
                             "digest; the installer puts it in the install's registry")
        return v

    @property
    def digest(self) -> str:
        """The `sha256:…` that `from:` names."""
        return self.source.rpartition("@")[2]


class GatewayChart(BaseModel):
    """One helm chart of the tool gateway. `values:` is a file relative to the
    stack file; the installer fills `{org}`, `{project}`, `{region}` and
    `{cluster}` in it before helm reads it."""

    model_config = ConfigDict(extra="forbid")

    release: str = Field(min_length=1)
    chart: str = Field(min_length=1)
    version: str = Field(min_length=1)
    values: str = ""

    @model_validator(mode="before")
    @classmethod
    def _keys(cls, data):
        return _only_keys(cls, data, "tool_gateway.charts")


class ToolGateway(BaseModel):
    """The tool gateway, a piece that is not a Gojira app: images copied into
    the install's registry by digest, helm charts installed in the order
    written, a folder of Kubernetes objects applied after them, and a
    namespace whose pods must be ready before the step is done. The file
    names every version; the installer knows none."""

    model_config = ConfigDict(extra="forbid")

    namespace: str = Field(default="agentgateway-system", min_length=1)   # where the charts go
    images: list[GatewayImage] = []
    charts: list[GatewayChart]
    objects: str = ""       # a folder relative to the stack file, applied with kubectl apply -f
    wait_for: str = ""      # the namespace whose pods must be ready; empty skips the wait

    @model_validator(mode="before")
    @classmethod
    def _keys(cls, data):
        return _only_keys(cls, data, "tool_gateway")

    @field_validator("charts")
    @classmethod
    def _a_chart(cls, v: list[GatewayChart]) -> list[GatewayChart]:
        if not v:
            raise ValueError("charts: names no chart; the tool gateway is installed from at least one")
        return v

    @model_validator(mode="after")
    def _one_of_each(self):
        for what, names in (("release", [c.release for c in self.charts]), ("image", [i.to for i in self.images])):
            if len(names) != len(set(names)):
                raise ValueError(f"two entries share a {what}: {names}")
        return self


def reason(exc: BaseException) -> str:
    """One sentence saying why a stack file did not read. A pydantic error's
    first line is a count ("1 validation error for Stack"); the reason is on the
    lines under it, so take the first error's message and where it points
    (QA on stack#31: the page said the count and never the why)."""
    errors = getattr(exc, "errors", None)
    if callable(errors):
        try:
            first = errors()[0]
        except Exception:
            first = None
        if isinstance(first, dict):
            msg = str(first.get("msg", "")).removeprefix("Value error, ")
            loc = ".".join(str(x) for x in first.get("loc", ()))
            return f"{msg} (at {loc})" if loc else msg
    return str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__


class Stack(BaseModel):
    gojira: Gojira = Gojira()
    cluster: Cluster
    apps: list[App] = Field(min_length=1)
    # How `stack upgrade` lands a pin on a deploy repo: a PR someone merges
    # (the review), or a direct push gated by the operator's own confirm.
    upgrade_gate: Literal["pr", "push"] = "pr"
    # `github: false`: an install with no GitHub of its own — no organization,
    # no App, no repository made. Every app is deployed from its contract
    # (image:, no deploy_repo:), the upstreams' own files are read anonymously
    # from their public repos, and Gojira is installed without a GitHub App
    # (Gojira v1.9.0 and later). The trial recipe, examples/stack-trial.yaml.
    github: bool = True
    # The tool gateway (agentgateway), when the install has one: not a Gojira
    # app but two images, helm charts and a folder of objects (ToolGateway).
    # Absent, nothing is installed for it and helm is never asked for.
    tool_gateway: ToolGateway | None = None

    @model_validator(mode="after")
    def _order(self):
        names = [a.name for a in self.apps]
        if len(names) != len(set(names)):
            raise ValueError(f"duplicate app names: {names}")
        if TOOL_GATEWAY in names:
            raise ValueError(f"an app may not be named {TOOL_GATEWAY}: that name is the tool_gateway: block's "
                             f"(`stack install <file> {TOOL_GATEWAY}`)")
        if not self.github:
            for a in self.apps:
                if not a.from_contract:
                    raise ValueError(f"{a.name}: github: false installs every app from its contract, and this one "
                                     + ("names a deploy_repo:" if a.deploy_repo else "has no image:")
                                     + "; drop github: false, or give it image: and no deploy_repo:")
                if any("{app_pem}" in s.arg for keys in (*a.secrets.values(), *a.configmaps.values())
                       for s in keys.values()):
                    raise ValueError(f"{a.name}: names the GitHub App's key ({{app_pem}}), and github: false "
                                     "installs no App")
        cabal_at = next((i for i, a in enumerate(self.apps) if a.bootstrap == "cabal"), None)
        for i, a in enumerate(self.apps):
            if a.needs_cabal() and (cabal_at is None or cabal_at > i):
                raise ValueError(
                    f"app {a.name!r} needs a cabal-token but no app with `bootstrap: cabal` "
                    "comes before it in the list"
                )
        return self

    @classmethod
    def load(cls, path: str | Path, values: dict[str, str] | None = None) -> Stack:
        """The file, with its `{org}` / `{project}` / `{region}` / `{cluster}`
        tokens filled from `values` first (stack.site): a stranger's file is
        read as written, the profile supplies the four. A token with no value is
        a ValueError naming it, before YAML sees the text."""
        import yaml

        from stack.site import fill

        # {app_pem} alone may stay in a stack file: it is the App's key wherever the
        # App card stored it, filled at read time from the install's env file
        text = fill(Path(path).read_text(), values or {}, allow=("app_pem",))
        return cls.model_validate(yaml.safe_load(text) or {})
