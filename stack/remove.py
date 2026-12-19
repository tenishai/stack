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


def state_checkout(cache_root: Path, project: str, cluster: str) -> Path | None:
    """The fetched Gojira release whose terraform state names this project's
    cluster: the one `terraform destroy` has to run from. None when no state
    on this machine names it (the cluster was made elsewhere, or by hand)."""
    for d in sorted(p for p in cache_root.glob("*") if p.is_dir()):
        f = d / STATE_FILE
        if not f.exists():
            continue
        try:
            state = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        for r in state.get("resources", []):
            if r.get("type") != "google_container_cluster":
                continue
            for inst in r.get("instances", []):
                a = inst.get("attributes") or {}
                if a.get("project") == project and a.get("name") == cluster:
                    return d
    return None


def packages_under(images: list[str], registry: str) -> list[str]:
    """Of `images` (full package paths a registry listing gave), the ones under
    `registry`: `<registry>/onigiri` is the room's, `<registry>-other/x` is not."""
    prefix = registry.rstrip("/") + "/"
    return sorted(i for i in images if i.startswith(prefix))
