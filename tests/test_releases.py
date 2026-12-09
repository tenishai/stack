"""Releases: what the picker lists, and which one the deploy repo runs."""

import pytest

from stack.clients import ToolError
from stack.model import Stack
from stack.runs import available_tags, current_release
from tests.fakes import FakeCrane, FakeGitHub

TEXT = (
    "cluster: {name: c, gcp_project: p, location: us-central1}\n"
    "apps:\n"
    "  - name: bab\n"
    "    repo: o/bab\n"
    "    image: r/agent-images/bab\n"
    "    releases: ghcr.io/o/bab\n"
    "    deploy_repo: o/bab-deploy\n"
    "  - name: kobo\n"
    "    repo: o/kobo\n"
    "    image: r/agent-images/kobo\n"
    "    source_image: ghcr.io/o/kobo    # the old name still reads\n"
    "    deploy_repo: o/kobo-deploy\n"
)


def test_tags_are_versions_newest_first():
    crane = FakeCrane()
    crane.tags_by["ghcr.io/o/kobo"] = ["v0.3.9", "latest", "v0.3.58", "0.4.0", "abc1234", "v0.3.10", "v1", "3361944"]
    stack = Stack.model_validate(__import__("yaml").safe_load(TEXT))
    assert stack.apps[1].releases == "ghcr.io/o/kobo"
    assert available_tags(stack.apps[1], crane) == ["0.4.0", "v0.3.58", "v0.3.10", "v0.3.9"]
    assert available_tags(stack.apps[1], crane, limit=2) == ["0.4.0", "v0.3.58"]
    with pytest.raises(ToolError, match="no releases"):
        available_tags(Stack.model_validate(__import__("yaml").safe_load(
            "cluster: {name: c, gcp_project: p, location: l}\napps: [{name: x, repo: o/x}]")).apps[0], crane)


def test_the_current_release_is_read_off_the_deploy_repo_by_digest():
    """The stack file carries no version, so what runs is the deploy repo's
    pin: the tag whose digest at releases: matches it, whatever the line's
    own words say (Gojira writes `repo@digest   # vX, set on Gojira by …`)."""
    stack = Stack.model_validate(__import__("yaml").safe_load(TEXT))
    kobo = stack.apps[1]
    crane = FakeCrane(digests={"ghcr.io/o/kobo:v0.3.58": "sha256:" + "b" * 64,
                               "ghcr.io/o/kobo:v0.3.10": "sha256:" + "a" * 64})
    github = FakeGitHub(repos={"o/kobo-deploy": {
        "gojira.yaml": "app: kobo\nimage: r/agent-images/kobo@sha256:" + "a" * 64 + "   # v0.3.10, set on Gojira by x\n"}})
    tags = ["0.4.0", "v0.3.58", "v0.3.10", "v0.3.9"]
    assert current_release(kobo, github, crane, tags) == "v0.3.10"
    # a pin that is none of the listed releases (a build of the install's own): nothing is current
    github.repos["o/kobo-deploy"]["gojira.yaml"] = "image: r/agent-images/kobo:9601c7c\n"
    assert current_release(kobo, github, crane, tags) == ""
    # no deploy repo to read: nothing is current, and nothing is asked of crane
    github.repos.clear()
    assert current_release(kobo, github, crane, tags) == ""
