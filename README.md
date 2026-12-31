# stack

## What is it? 

A UI application letting you install the tenish stack on Google Cloud: from an empty project.
## Quickstart

```bash
git clone https://github.com/tenishai/stack && cd stack
uv venv .venv && uv sync --locked --extra ui
.venv/bin/stack ui          # localhost:8097
```

There are 2 steps to installing the kobo stack on a gcloud cluster. 

Step 1. Install Gojira (You'll see a button) which is the cicd fella that the kobo stack uses. This bit
also makes service accounts and other things for you, so it'll take a bit. 
Step 2. Install the base apps. As of now there are 4 apps that work together to provide
the ecosystem that kobo and the agents use. 

Now, here's some LLM generated stuff for your model to read:

Before you start you need: a throwaway GCP project with billing and Owner on it;
a GitHub organization you administer; `gcloud`, `kubectl`, `gh`, `terraform`,
`uv` and `crane` (no Docker), with `gcloud` and `gh` logged in; about an hour. The guide's
[table](docs/install.md#before-you-start) has the notes on each.

Nothing in `examples/stack.yaml` is edited: it carries `{org}`, `{project}`,
`{region}` and `{cluster}`, and the profile fills them. Every app comes from a
published image; nothing is built and nothing is cloned. Rerunning is safe:
every step reads before it writes. The same from a terminal:

```bash
.venv/bin/stack env examples/stack.yaml --env-file gojira.env --gojira-repo ../gojira \
    --set org=<your org> --set project=<your project> --set region=us-central1 --set cluster=gojira-sandbox
.venv/bin/stack install examples/stack.yaml --merge-setup-prs \
    --env-file gojira.env --set org=… --set project=… --set region=… --set cluster=…
```

`examples/dogfood.yaml` is our own install: the same apps built from their
source repos on our cluster. Read it for the shape; run the one above.

## What a run does

A run (**Install** on the page, or `stack install`) registers the cluster,
connects each app in the file's order, waits for Gojira to provision it, applies
the cluster objects and ConfigMaps the app needs, creates its Secrets from the
sources the file names, waits for a person to merge the setup PR (or merges it,
when told to), deploys when a reconnect came back empty, and waits for the pods.
When an app is the switchboard (cabal), it catches the one-time bootstrap code
from the pod's log, logs in, and mints the tokens the later apps need. When an
app declares a `setup:` command (kobo), the run executes it in the app's pod
once the pods are ready.

Run it twice and the second run finds everything present and says so.

## Why

Bringing the stack up by hand on a fresh install took about 25 touches across
two people (2026-10-08): six Secrets, three merges, a ClusterRole, a ConfigMap,
four connects, a login inside a five-minute window, two minted tokens, a CI
dispatch, three syncs. Half were sequencing a stranger shouldn't have to know
(kobo's ClusterRole before kobo; cabal before its tokens; tokens before liminal
and kobo). This file is that sequence written down.

## The file

See [examples/stack.yaml](examples/stack.yaml) (published images) and
[examples/dogfood.yaml](examples/dogfood.yaml) (our build-from-source install). Apps are listed in
dependency order. Every Secret and ConfigMap value is a *source*, never a value:

| Source | Meaning |
| --- | --- |
| `file:<path>` | the bytes of a file (trailing newline stripped); a relative path is relative to the stack file |
| `generate:<n>[:<name>]` | n random bytes, base64, made once and kept in `.generated/` (mode 600) beside the file; a named value is one value for every source in the stack that names it |
| `gojira-token` | the install's own API token, read from Gojira's Secret |
| `template:<path>` | a file with `{gojira_token}` filled in; relative like `file:` |
| `cabal-token:<sub>:<scope>` | a 90-day service JWT minted on the cabal this run brought up; scope `operator` is the operator token the run logged in with (cabal mints no long-lived operator tokens), which lasts `[cabal] operator_token_ttl_seconds` of cabal's identity file |
| `literal:<text>` | the text itself; for names, never for secrets |

An app with `cluster_objects` names files in its repo (cloned under `--repos`)
that an operator applies once: a ClusterRole Gojira then binds through
`cluster_roles`. `bootstrap: cabal` marks the switchboard. An app with
`auto_merge_setup_pr: true`, or a run with `--merge-setup-prs`, merges its own
setup PR; otherwise the run prints the link and waits. `setup:` is a command
run in the app's pod once its pods are ready (kobo's `python -m
kobo_api.bootstrap` makes the buckets, the skills repo and the personas), with
`restart: true` when the app reads what it made at start; it runs when the app
was not fully up before the run and when the app is installed by name. `agents:` on the room
names agents the run asks the room to make once it is up, through the room's own Create from
inside its pod, and waits for each to run (the room composes it and hands it to Gojira itself);
same rule for when it runs as `setup:`, and an agent the room already has is left as it is. `door: <local>:<port>` is what
you open when the run is done: the page's **Open** button port-forwards the
app's Service there, and `stack install` prints the command.

One optional top-level block, `tool_gateway:`, installs a tool gateway that is not a Gojira app:
images copied into the install's registry by digest, helm charts, and a folder of Kubernetes
objects. It needs `helm`. `stack install <file> tool-gateway` installs it alone. The example files
do not carry it yet; see [docs/install.md](docs/install.md#the-tool-gateway-optional-block).

## Software you did not write

An app can be a published image instead of a repo to build (Gojira's `image:`,
tenishai/gojira#108). The entry names the upstream repo (for its `k8s/base` and
any cluster objects, read from a clone under `--repos` when there is one and
from GitHub when there is not), the image, and a repo of your own for the
installer to write and connect:

```yaml
  - name: cabal
    repo: tenishai/cabal                       # the upstream: its k8s/base travels
    image: us-central1-docker.pkg.dev/acme-prod/agent-images/cabal   # where the install deploys from: no version
    releases: ghcr.io/tenishai/cabal           # where versions are published
    deploy_repo: acme/cabal-deploy             # created if missing; gojira.yaml + k8s/base, nothing else
    contract:                                  # merged last into that gojira.yaml: the install's facts
      env: { VERTEX_PROJECT: acme-prod }
      identity: { gcp_roles: [roles/aiplatform.user] }
      data_mount: null                         # a key set to null removes the upstream's key
```

The upstream's `build_args`, `arch` and `node_selector` are left behind: nothing
is built, and the platform's architecture is the install's. The deploy repo is
pushed directly (it exists for exactly this content); a rerun with identical
content pushes nothing. Your deploy identities must be able to read the image's
registry; a private Artifact Registry wants `roles/artifactregistry.reader`.

The stack file carries no versions. On a fresh deploy repo, Install resolves the
newest version tag at `releases:`, copies that image into `image:`'s registry
when it is another one (crane), and writes the pin — `image: <repo>:<tag>@<digest>`
— into the deploy repo's gojira.yaml. From then on the pin is the deploy repo's:
Gojira's app page moves it (an upgrade), and a later Install press keeps the
line it finds there, word for word. `version: v0.3.98` pins a release on
purpose, and Install writes that one. The old shape, a tag or digest on
`image:`, still reads: it is a pin on purpose too, written as it is.

Files only your install knows about, such as an ExternalSecret naming your own
vault path, go in `base_files:` (paths relative to the stack file). The
installer writes each one into the deploy repo's `k8s/base` and lists it in
that directory's kustomization; Gojira keeps only resources a kustomization
names, so a file that isn't listed would sit in the repo and leave the build.
A base file may not share a name with one of the upstream's own.

**Without a deploy repo** (Gojira v1.8.1 and later, tenishai/gojira#198): leave
`deploy_repo:` out and no repository is made at all. The installer builds the
same contract it would have written into the deploy repo (the upstream's
gojira.yaml, `contract:` merged in, the pin resolved the same way) and sends it
to Gojira with the upstream's own `k8s/base` files (not the ones Gojira
generated, which carry its header) and your `base_files:`. Gojira stores them,
copies the image into its registry by digest, applies it and waits for the roll.
The namespace, configmaps and Secrets are made before that, since Gojira's
deploy waits for the pods to be ready. A rerun sends nothing unless the contract
or a file changed; a press on Gojira's page moves the pin in the contract it
holds, and a later Install keeps it. `examples/stack.yaml` is written this way.
An older Gojira refuses the request, and the run says so.

```yaml
    base_files: [prod/kobo/externalsecret-okta.yaml]
```

## Upgrading

An upgrade is a press on Gojira's app page (Gojira v1.6.0 and later): the deploy
repo the installer writes carries `releases:` (gojira#182), so the page lists
the releases above the running one, and a press copies the image into the
install's registry, writes the pin into the deploy repo as Gojira, applies,
waits for the roll and records who pressed. Nothing on a laptop, no pin pull
request, nothing in the stack file to bring up to date afterwards: the file
carries no version.

`stack upgrade stack.yaml <app> [--to TAG]` and the page's release picker are
the same press from here, for a machine that has the installer: the run asks
Gojira for `--to`'s release (else what the file pins with `version:`, else the
newest at `releases:`) and is done only when the deployment runs the new digest
with every pod ready — the receipt, not a green run. An app already at its
digest says so and is skipped. On a Gojira older than v1.5.0 the run lands the
pin itself, as below.

```yaml
  - name: kobo
    repo: tenishai/kobo
    image: us-east4-docker.pkg.dev/acme-prod/agent-images/kobo   # no version here
    releases: ghcr.io/tenishai/kobo         # where releases are published
    deploy_repo: acme/infra-kobo-deploy
```

On an older Gojira, how the pin lands is the file's `upgrade_gate`: `pr` (the
default) opens a pull request and waits for a person's merge — the review;
`push` lands it directly, and your running the command is the gate. An app that carries a
`data_mount` is refused without `--yes`: back up the PVC first. The pin
push's own CI run fails the contract check by design (the workflow still
carries the old contract sha); the provision that follows regenerates it.

## Changing a setting

Install leaves a Secret that exists alone. A config file the stack file fills
from a `template:` (kobo's `kobo-config`) is written again with
`stack config stack.yaml <app>`, which says which keys differ from the running
file, and `--write`, which writes them and restarts the app. A key the template
leaves as `<SOMETHING>` keeps its running value and a key only the running file
has is kept. Key names are said, values never. See docs/install.md.

## Buttons

```
.venv/bin/stack ui            # http://127.0.0.1:8097
```

The same files behind buttons (stack#12). A **profile** is one install: a
name and paths — the stack file (the one that ships with the installer unless
its settings say otherwise), the env file Gojira's values go to
(`~/.config/stack/<name>/gojira.env`), and the kubeconfig (the machine's own
for a cluster it knows, `~/.kube-<name>/config` for one the install makes) and
cloud account every call is pinned to, so nothing depends on a shell export
(the wrong-context class of accident lives entirely in the shell). The list is
`~/.config/stack/profiles.yaml`, or `$STACK_PROFILES`; it holds paths, never
contents. A profile's page shows what its stack file says, and its buttons:

- **Install Gojira** — when the profile's context has no Gojira, or no cluster
  yet and the env file says terraform owns it, the page runs Gojira's own
  `install.sh` from the newest Gojira release (or the one the stack file pins
  as `gojira.version`), fetched once into `~/.cache/stack/gojira/<version>`,
  with the env file the four things wrote. Its lines stream like any run's. On an installed Gojira the
  stage collapses to "vX is on this cluster" and the button goes quiet: "Upgrade to vY" when a newer
  release has been fetched, else "Reinstall with changed settings"; idempotent either way.
- **Check** — preflight. Tools on PATH, every file the stack file names,
  whether gh is logged in and its token sees the repos' orgs (a token with
  no SSO grant lists nothing and says nothing), the kube context, and each
  app's state on Gojira: its row, its pods, what it runs (and, when the file
  still pins a version, that against the pin). Each row names what is
  missing and whose hands fix it; the page runs under your credentials and
  can grant nothing.
- **Releases** — for an app with `releases:`, the app table lists the version
  tags published there, newest first, less the one the deploy repo pins (read
  by digest). Pick one and press *Upgrade to*: the run asks Gojira for it. The
  stack file is not written. An app without `releases:` says so in its row.
- **Install all N** / **Install again** — the command line's engine. The apps
  stage carries Install all N until every app in the file is on the cluster;
  after that each row shows what the app runs (read from the cluster) and
  Install again folds under the table, on the apps you tick (Upgrade needs
  its apps named). Pressing is the review: the PRs a run opens on the install's own
  repos (setup PRs, pins) are merged by the run and linked in its lines, so
  the only gate left is the backup box for an app with a `data_mount`. The
  run's lines appear as they happen; a stop is the same sentence the terminal
  prints, in red. One run at a time, on localhost only; runs live while
  `stack ui` does.
- **Open** — on a finished run, an app that declares a `door:` (kobo) gets a
  card: the page holds the port-forward and the URL opens the room.

The start-to-finish install, from an empty project through Gojira to the room,
is [docs/install.md](docs/install.md).

## What it needs

`kubectl` on the install's context, `gh` logged in with access to the repos,
`gcloud` on the project, `git` and `terraform` for Install Gojira, and for `upgrade`,
`crane` (its registry auth comes from your docker credential helpers:
`gcloud auth configure-docker <host>` covers Artifact Registry). Gojira is
reached through a port-forward of its Service unless `gojira.url` is set.
Before touching anything a run names the kubectl context it will use;
`stack install` refuses one without Gojira's namespace, and the page offers
Install Gojira there instead. `gojira.kube_context` pins
the context (the dogfood file does), and every kubectl call answers or fails
within seconds rather than waiting on a cluster that is not there. A stack file
brings exactly one thing from your machine: the GitHub App's private key; its
config files travel with it (`examples/stack/`, `examples/dogfood/`) and its
keys are generated on the first run. `--repos` is optional: an upstream's
`k8s/base` and cluster objects are read from GitHub when no clone is there.

## Runs outlive the page

Every run is also a file under `runs/` beside the profiles file
(`~/.config/stack/runs/<id>.jsonl`, mode 600): its lines as they were said, and
how it ended. A restarted `stack ui` lists them all. A run the UI stopped under
shows as failed with one line saying so; press again and the engine, which
reads before it writes, continues where the cluster is. The files hold paths
and ids, never a key or a token: nothing the run says is secret.

## What it refuses

To merge a PR on a repo you own unless you said so; to touch anything the file
does not name; to write a Secret value anywhere but the cluster (generated
keys are the one exception, kept in a 600 file so a rerun does not rotate a
key a running app already holds).

## Development

```
uv venv .venv && uv sync --locked   # the lock is the pin; --locked refuses a stale one
.venv/bin/python -m pytest -q
.venv/bin/ruff check stack tests
```

The tests run the installer against fakes of the four hands (Gojira's API,
kubectl, gh, cabal), including the checked-in example end to end.

## Community

[CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md),
[SUPPORT.md](SUPPORT.md), [SECURITY.md](SECURITY.md), [CHANGELOG.md](CHANGELOG.md),
[ARCHITECTURE.md](ARCHITECTURE.md).

## License

[MIT](LICENSE). Copyright (c) 2026 tenish and the stack contributors.
