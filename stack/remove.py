"""Removing an install: the reverse of the page's three stages, as one press.

Gojira's own `scripts/uninstall.sh` does most of it, in the one order that
works (the apps through Gojira's API while it still runs, the door, its
namespace, then `terraform destroy`, then with --purge what the apps shared,
then a sweep that lists what is left). Two things it cannot know are the
stack's to remove: the room publishes each agent's files to a registry
(`bundle_registry`) that would otherwise keep the image repo alive, and the
room's two buckets. And `terraform destroy` only knows the cluster from the
state beside it, which lives in the fetched Gojira release that made it, not
in whichever release is newest on this machine.

A third thing is the stack's when the file has a `tool_gateway:` block: the
gateway is not a Gojira app, so Gojira's uninstall does not know it. Its
objects and its helm releases are removed while the cluster still answers.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from stack import site as _site
from stack.clients import HelmClient, KubectlClient, ToolError
from stack.model import Stack, ToolGateway

STATE_FILE = Path("terraform") / "terraform.tfstate"
BUCKET_KEYS = ("skills_bucket", "personas_bucket")


@dataclass
class Leftovers:
    """What only the stack knows the install made: read from the `template:`
    files its secrets name, filled with the profile's values."""
    bundle_registry: str = ""          # where the room publishes each agent's files
    buckets: list[str] = field(default_factory=list)


def leftovers(stack: Stack, values: dict[str, str], stack_dir: Path) -> Leftovers:
    """The room's bundle registry and buckets, from the templates the stack
    file's secrets are made of (kobo's config). A template that is missing or
    does not read as YAML names nothing; the sweep at the end still lists what
    is left."""
    out = Leftovers()
    for app in stack.apps:
        for files in app.secrets.values():
            for src in files.values():
                if src.kind != "template":
                    continue
                path = src.path if src.path.is_absolute() else stack_dir / src.path
                try:
                    text = path.read_text()
                    doc = yaml.safe_load(_site.fill(text, values, allow=(_site.OPERATOR, *_site.LATE_TOKENS))) or {}
                except (OSError, ValueError, yaml.YAMLError):
                    continue
                if not isinstance(doc, dict):
                    continue
                out.bundle_registry = out.bundle_registry or str(doc.get("bundle_registry") or "")
                for key in BUCKET_KEYS:
                    name = str(doc.get(key) or "")
                    if name and name not in out.buckets:
                        out.buckets.append(name)
    return out


def _first_line(exc: BaseException) -> str:
    text = str(exc).strip()
    return text.splitlines()[0] if text else exc.__class__.__name__


def tool_gateway(gw: ToolGateway, stack_dir: Path, open_kubectl: Callable[[], KubectlClient],
                 open_helm: Callable[[], HelmClient]) -> Iterator[str]:
    """Remove what the `tool_gateway:` block installed, the reverse of its
    install: the objects in its folder first (one that is not there is fine),
    then each helm release, last installed first (a release that is not there
    is fine). Yields one line per thing done. Nothing here stops a remove: a
    cluster that does not answer, a missing tool or a refused delete is said
    in one line and the rest goes on, since the cluster itself is usually
    removed right after. The images it copied sit in the install's registry,
    which Gojira's uninstall removes whole."""
    try:
        kubectl = open_kubectl()
        answers = kubectl.namespaces() is not None
    except ToolError as exc:
        yield f"the tool gateway is left as it is: {_first_line(exc)}"
        return
    if not answers:
        yield "the cluster does not answer, so the tool gateway is left to be removed with the cluster"
        return
    if gw.objects:
        folder = Path(gw.objects).expanduser()
        folder = folder if folder.is_absolute() else stack_dir / folder
        if not folder.is_dir():
            yield f"no folder {folder}, so the tool gateway's objects are not deleted"
        else:
            try:
                kubectl.delete_file(str(folder))
                yield f"deleted the tool gateway's objects ({gw.objects})"
            except ToolError as exc:
                yield f"the tool gateway's objects were not all deleted: {_first_line(exc)}"
    try:
        helm = open_helm()
    except ToolError as exc:
        yield f"the tool gateway's charts are left: {_first_line(exc)}"
        return
    for chart in reversed(gw.charts):
        try:
            gone = helm.uninstall(chart.release, gw.namespace)
        except ToolError as exc:
            yield f"the chart {chart.release} was not removed: {_first_line(exc)}"
            continue
        yield (f"removed the chart {chart.release} from {gw.namespace}" if gone
               else f"no chart {chart.release} in {gw.namespace}")


def state_names(state_file: Path, project: str, cluster: str) -> bool:
    """Whether a terraform state file holds this project's cluster."""
    try:
        state = json.loads(state_file.read_text())
    except (OSError, ValueError):
        return False
    for r in state.get("resources", []):
        if r.get("type") != "google_container_cluster":
            continue
        for inst in r.get("instances", []):
            a = inst.get("attributes") or {}
            if a.get("project") == project and a.get("name") == cluster:
                return True
    return False


def state_checkout(cache_root: Path, project: str, cluster: str) -> Path | None:
    """The fetched Gojira release whose own terraform/ holds state naming this
    project's cluster: where an install made before the state moved in with
    the profile (`terraform_dir`) left it. None when none does."""
    for d in sorted(p for p in cache_root.glob("*") if p.is_dir()):
        if (d / STATE_FILE).exists() and state_names(d / STATE_FILE, project, cluster):
            return d
    return None


def has_state_for(tf_dir: Path, project: str, cluster: str) -> bool:
    """Whether the install's terraform directory holds state for its cluster:
    `terraform destroy` knows the cluster only from this."""
    return (tf_dir / "terraform.tfstate").exists() and state_names(tf_dir / "terraform.tfstate", project, cluster)


def terraform_dir(profile_dir: Path, checkout: Path, cache_root: Path, project: str, cluster: str) -> tuple[Path, str]:
    """The install's own terraform directory, beside its env file: the release's
    terraform files copied in (every run, so a newer release's files apply),
    the provider lock kept from the first, and the state staying here across
    releases. Gojira's scripts read it as TF_DIR. Two installs from one machine
    with the same Gojira release no longer share one state (and one cluster
    name), and the state no longer lives with whichever release is cached.

    An install made before this kept its state in the fetched release's
    terraform/; the first run after moves it here and says so (the note)."""
    d = profile_dir / "terraform"
    d.mkdir(parents=True, exist_ok=True)
    src = checkout / "terraform"
    for f in src.glob("*.tf"):
        shutil.copy2(f, d / f.name)
    lock = src / ".terraform.lock.hcl"
    if lock.exists() and not (d / lock.name).exists():
        shutil.copy2(lock, d / lock.name)
    note = ""
    if not (d / "terraform.tfstate").exists():
        old = state_checkout(cache_root, project, cluster)
        if old is not None:
            for name in ("terraform.tfstate", "terraform.tfstate.backup"):
                f = old / "terraform" / name
                if f.exists():
                    shutil.move(str(f), str(d / name))
            note = (f"terraform's state for {cluster} moved from {old / 'terraform'} to {d}: "
                    "it stays with this install now, whichever Gojira release is fetched next")
    return d, note


def packages_under(images: list[str], registry: str) -> list[str]:
    """Of `images` (full package paths a registry listing gave), the ones under
    `registry`: `<registry>/onigiri` is the room's, `<registry>-other/x` is not."""
    prefix = registry.rstrip("/") + "/"
    return sorted(i for i in images if i.startswith(prefix))
