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
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from stack import site as _site
from stack.model import Stack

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


def _state(state_file: Path) -> dict:
    try:
        return json.loads(state_file.read_text())
    except (OSError, ValueError):
        return {}


def state_names(state_file: Path, project: str, cluster: str) -> bool:
    """Whether a terraform state file holds this project's cluster. The one
    question the release scan asks: an old state that happens to be about the
    same project (an earlier install, torn down by hand) is not this install's
    (a project-wide match moved one such state into a fresh profile, 2026-12-30)."""
    for r in _state(state_file).get("resources", []):
        if r.get("type") != "google_container_cluster":
            continue
        for inst in r.get("instances", []):
            a = inst.get("attributes") or {}
            if a.get("project") == project and a.get("name") == cluster:
                return True
    return False


def state_holds(state_file: Path, project: str) -> bool:
    """Whether a terraform state file still holds anything of the project's:
    the cluster, or, after a destroy that got part way (the cluster gone, the
    database server's endpoint not), whatever is left. One Gojira per project,
    so for the install's own state the project alone says there is something
    left to remove."""
    for r in _state(state_file).get("resources", []):
        if r.get("mode") == "data":
            continue
        for inst in r.get("instances", []):
            if (inst.get("attributes") or {}).get("project") == project:
                return True
    return False


def state_resources(tf_dir: Path) -> list[str]:
    """What terraform's state in `tf_dir` still holds, as addresses
    (`google_sql_database_instance.postgres[0]`): after a destroy, anything
    here is still in the project, whatever a sweep that never heard of it
    says. Empty when there is no state."""
    out: list[str] = []
    for r in _state(tf_dir / "terraform.tfstate").get("resources", []):
        if r.get("mode") == "data":
            continue
        for inst in r.get("instances", []):
            key = inst.get("index_key")
            suffix = "" if key is None else (f"[{key}]" if isinstance(key, int) else f'["{key}"]')
            out.append(f"{r.get('type')}.{r.get('name')}{suffix}")
    return out


def state_checkout(cache_root: Path, project: str, cluster: str) -> Path | None:
    """The fetched Gojira release whose own terraform/ holds state naming this
    project's cluster: where an install made before the state moved in with
    the profile (`terraform_dir`) left it. None when none does."""
    for d in sorted(p for p in cache_root.glob("*") if p.is_dir()):
        if (d / STATE_FILE).exists() and state_names(d / STATE_FILE, project, cluster):
            return d
    return None


def has_state_for(tf_dir: Path, project: str, cluster: str) -> bool:
    """Whether the install's own terraform directory holds anything of it:
    the cluster (`terraform destroy` knows it only from this), or what a
    destroy that got part way left. `cluster` is kept for the callers' words."""
    del cluster
    return (tf_dir / "terraform.tfstate").exists() and state_holds(tf_dir / "terraform.tfstate", project)


def terraform_dir(profile_dir: Path, checkout: Path, cache_root: Path, project: str, cluster: str) -> tuple[Path, str]:
    """The install's own terraform directory, beside its env file: the release's
    terraform files copied in (every run, so a newer release's files apply),
    the provider lock kept from the first, and the state staying here across
    releases. Gojira's scripts read it as TF_DIR. Two installs from one machine
    with the same Gojira release no longer share one state (and one cluster
    name), and the state no longer lives with whichever release is cached.

    An install made before this kept its state in the fetched release's
    terraform/; the first run after moves it here and says so (the note).

    The stack's own terraform files (stack/terraform: the Postgres piece) go in
    beside Gojira's, every run too: Gojira's tf_apply applies both as one root
    with one state, and each makes nothing unless its variables say so."""
    from stack.postgres import TERRAFORM_FILES

    d = profile_dir / "terraform"
    d.mkdir(parents=True, exist_ok=True)
    src = checkout / "terraform"
    for f in (*src.glob("*.tf"), *TERRAFORM_FILES.glob("*.tf")):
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
