# Changelog

All notable changes to the installer are documented here. The format loosely
follows [Keep a Changelog](https://keepachangelog.com/). There are no tagged
releases yet; everything is under Unreleased.

## [Unreleased]

### Fixed

- **Remove's verdict is the sweep.** On the first real press the project ended empty, but
  Gojira's uninstall had exited 1 over four image deletions the registry refused for a few
  seconds and its own purge then finished, and the page said the install was not removed.
  The run now runs the script's `--check` whatever its exit code: nothing left means
  removed, with an amber line counting the failures a later step finished; anything left
  is the reason the run stopped, by name.

- **terraform's state lives with the install, not with the fetched release.** The first
  real Remove press stopped before it began: the cached release's `terraform/` still held
  the state of a cluster deleted by hand, so a new cluster of another name read as
  "replace" and `install.sh` refused, and two installs from one machine with one Gojira
  release shared one state. Install Gojira and Remove now hand the scripts a terraform
  directory beside the profile's env file (`~/.config/stack/<name>/terraform`, `TF_DIR`):
  the release's files copied in each run, the state staying across releases, providers
  shared through one plugin cache. An older install's state is moved over on its first
  run after this, and the run says so.

### Added

- **A `tool_gateway:` block: a tool gateway that is not a Gojira app.** A stack file may
  name one piece that Gojira does not deploy: images copied into the install's registry
  by digest, helm charts installed in the order written (a values file is filled with
  the four values first), a folder of Kubernetes objects applied with `kubectl apply -f`,
  and a namespace to wait for. The run installs it after the cluster is registered and
  before the apps; `stack install <file> tool-gateway` installs it alone, and installing
  it again after changing the block is the upgrade. helm is a new hand, asked for only
  when the file has the block, and it always acts on the install's kube context. Check
  gains rows under "The tool gateway" (helm and crane, the files, the Gateway API kinds
  on the cluster, and whether the stack file and the config template agree), and Remove
  deletes the objects and the helm releases before Gojira's uninstall runs. A key the
  block does not know is an error. Example files are in `examples/stack/tool-gateway/`.
  The example stack files do not carry the block yet and still install the first gateway.

- **`stack config`: a config file written again from its template.** Install leaves a
  Secret that exists alone, so a setting changed in a template reached a running install
  only when someone edited the Secret by hand. `stack config <file> [app…]` fills each
  `template:` again, compares it with what the app holds and says which keys differ;
  `--write` writes them and restarts the app. The template's value wins for each key it
  names, a key it leaves as `<SOMETHING>` keeps its running value, and a key only the
  running file has is kept and named. Key names are said, values never. Command line
  only for now.

- **Check says when the room runs on its own settings.** A config that names an
  organization and no settings repository gets a row: fine when it names its two catalog
  buckets, a stop when one is blank (kobo would start with no catalogs).

- **Remove this install.** A fold under the install's page, confirmed by typing the
  cluster name, that removes everything the install made in the project and nothing
  else: the room's agent files in the registry and its buckets (the two things only the
  stack knows), then Gojira's own `scripts/uninstall.sh --purge` from the fetched release
  whose terraform state made the cluster (the newest release on the machine is not always
  that one; when no state names the cluster the run says the cluster may be left), then
  the script's `--check` as the verdict: "<project> holds nothing of this install", or the
  rows of what does. Clean install, clean delete. The project, the services it turned on
  and anything else in it stay; Remove profile forgets the install on this machine after.

- **The install page knows where you are.** Three stages in the order a person does
  them, Check, Gojira, the apps, and the one they are on carries the page's one coloured
  button; a stage that is done collapses to a line ("v1.10.4 is on this cluster", "4
  installed") with its actions gone quiet (Check again, Reinstall with changed settings or
  Upgrade to vX, Install again under a fold). The apps stage is *Install the apps* with
  **Install all N** until every app in the file is on the cluster, then *Apps*: what each
  one runs, read from the cluster into its row after the page (running · v0.3.109 · Open;
  starting; not all up; not installed), with the release picker only for apps that are
  there. A check older than the last install says "not checked since the last install"
  instead of a verdict about a cluster that is gone. Runs are History, below, in the
  run's own words. A cluster the page cannot read offers no install into it and says so.
- **The run page leads with the outcome.** Its title says what the run is in words
  ("Installing Gojira", "Every app is installed", "Installing kobo stopped"); a finished
  run opens with one sentence (how long it took and, when it stopped, why) and the one
  thing to press next (Install the apps, Back to the install); a run that is going says
  how long so far and what it waits on. The tools' lines sit under a fold: open while the
  run goes and when it stopped, closed when it is done. Colour codes a tool wrote for a
  terminal are stripped where a line is recorded, so "[1m" and "[0m" no longer dress
  every terraform line.
- **Open stays open.** The port-forward behind the Open button is started again when it
  drops (a pod restart under it), as long as it lives a while between drops; one that
  dies at once three times is given up and the page says so. A room that was open no
  longer answers "NetworkError" on the next click.
- **The run can end with an agent to talk to.** `agents:` on the room names agents
  the run asks the room to make once it is up, through the room's own Create from
  inside its pod, the way a person would; the run shows each step the room reports
  (compose, deployment setup, hello) and stops in the room's words when it says no
  or an agent does not come up. An agent the room already has is left as it is. The
  trial file asks for the sample agent `onigiri`; its room hands agents to Gojira
  (`delivery_backend: gojira`, kobo 0.3.109 and later) with `bundle_registry` and the
  registry writer role already set, so a trial install ends with someone to talk to.
- **The trial file no longer overrides kobo's mounts.** kobo 0.3.109 marks its GitHub
  App key mount optional itself (tenishai/kobo#671), so the workaround is gone.

### Changed

- **The room's template names no settings repository.** From kobo 0.3.139 a room that
  names its two catalog buckets runs on its own config file alone, so
  `examples/stack/kobo-config.template.yaml` drops `org_repo`: every setting is in the
  template. kobo's bootstrap still makes `<org>/kobo-config`; the room does not read it.
  An install that already runs is not touched (its Secret exists).

- **The agents' runtime in both templates is v0.19.1** (was v0.10.0), by digest.

- **The trial room belongs to the person who installed it.** A room with no sign-in
  cannot tell callers apart, so every caller was nobody: no Admin section, agents made
  by "Unknown" (seen on the first trial run with kobo 0.3.109). The trial template now
  names the install's Google account as the room's `home_person` and turns the Admin
  section on (`admin_panel: true`), both kobo 0.3.108 and later.

- **Both files run on the Gemini models Vertex serves today.** The 2.5 family is
  retired (a regional call 404s), so the room, the switchboard's personas and the
  model proxy name `gemini-3.8-flash` and `gemini-3.1-pro-preview`, served from the
  `global` location. The proxy's model list is now the install's own file
  (`examples/stack/litellm-config.yaml`, mounted over the image's), so a model
  change is an edit here, not a release of the proxy image.

- **The check says what to do next.** Its last line is a verdict and the next
  press ("Nothing is missing. Gojira isn't installed yet, so the apps can't be
  checked until it is. Next: go back to trial1 and press Install Gojira"; "N
  things are missing (in red above). Fix them, then run the check again"), a
  finished check offers "Back to <name>", and when Gojira isn't there the check
  says so once instead of once per app. Rows sit under On this machine, GitHub,
  The cluster and one heading per app, where "tools" appeared three times. On
  the install's page a clean check turns the Check stage green, "no cluster
  yet" is no longer red (it is the expected state), and Install Gojira is the
  plain button once a check has passed. Found on the first trial run
  (2026-12-16): the page listed facts and left the verdict to the reader.
- **Trying it without GitHub is the default, and can be chosen.** Gojira
  installs without a GitHub App (v1.9.0) and kobo starts a room with no GitHub
  organization (v0.3.106), so the add form no longer greys the choice out.
  The page says what the trial lacks: making your own agents needs GitHub
  until kobo can hand them to Gojira (tenishai/kobo#655).
- **The first page says what the stack is**: "The stack lets you spin up AI
  agents and coordinate them." (Shaz's words), above what an install is.
- **The first page speaks plainly.** It is called Installs (it said Profiles
  and Installs for the same thing), says in one line what an install is, and
  every hint under a box is in everyday words: no "room", "personas", "picks"
  or "paths only". The button says Continue, because nothing installs until
  the next page; the without-GitHub choice says "coming soon" and what that
  means today. An empty list of installs is no longer shown. AGENTS.md gains
  "Words in the UI".
- **GitHub is the add form's default until the trial is ready.** The trial
  needs a Gojira release that installs without an App and a kobo release whose
  bootstrap runs without an organization (kobo#656); neither is out, so the
  form picks "Use my GitHub organization" and the trial choice is greyed out,
  with a line saying it can't be chosen until those releases are out.

### Added

- **Try it without GitHub.** Adding a profile asks one question, with or
  without GitHub, and picks one of two recipes: `examples/stack.yaml` (your
  organization and a GitHub App) or the new `examples/stack-trial.yaml`. The
  trial says `github: false`: the page asks three things (no organization) and
  shows no App card, the env file carries no App (Gojira v1.9.0 installs
  without one), Check has one GitHub row and needs no `gh`, and the apps'
  upstream files are read anonymously from their public repos
  (`PublicGitHub`). kobo runs on its own config (no config or skills repo). A
  stack file with `github: false` refuses an app with a `deploy_repo:` or one
  that names the App's key. Agents the room makes still need GitHub
  (tenishai/kobo#655).

### Changed

- **The page says what an app without a repository is.** The GitHub
  organization's help, the GitHub App card, the Apps section's intro, the
  Version column and the run's "pin is kept" line still described one deploy
  repo per app (the stranger run of 2026-12-13 read them beside "no
  repository"). They now say the apps need none, the pin is in Gojira's
  contract, and the org and the App are for kobo's own repos and any
  `deploy_repo:` app.

### Fixed

- **A configmap key with a dot reads back.** The installer read
  `cabal-config`'s `identity.toml` as `{.data.identity.toml}`, a two-step path
  to JSONPath that always came back empty, so every rerun rewrote cabal's
  configmap and restarted cabal. The dot is escaped now; an unchanged
  configmap is left alone.
- **Secrets before configmaps for an app without a repository.** A changed
  configmap restarts the running app and waits for it; that pod must find its
  Secrets (the stranger run of 2026-12-13 waited five minutes on a pod whose
  Secret was not made yet).

### Fixed

- **A generated key is one a Fernet key reads.** `generate:N` wrote standard
  base64, which puts a `+` or `/` in three keys of four; cabal's master key is
  a Fernet key (url-safe base64) and cabal 0.7 refused to start on one (the
  stranger run of 2026-12-13, CrashLoopBackOff). Generated values are url-safe
  base64 now: the same bytes, an alphabet every consumer reads. A key already
  in `.generated/` is kept as it is.
- **A dropped tunnel to Gojira is reopened.** The port-forward the installer
  talks to Gojira through dropped thirteen minutes into the same run and the
  run died on a connection reset. Every call to Gojira is tried once more after
  the tunnel is reopened and Gojira answers `/healthz`.
- **A repo that is not there is not a forward.** The Check's org-config row
  read GitHub's 404 body (which `gh api` prints on stdout, past `--jq`) as the
  name `<org>/kobo-config` forwards to, and failed the row on a fresh org
  (the stranger run of 2026-12-13). Only an owner/name counts as an answer now.

### Changed

- **Image apps need no deploy repo** (tenishai/gojira#198; Gojira v1.8.1 and
  later). An app with `image:` and no `deploy_repo:` is sent to Gojira as a
  contract with the upstream's own `k8s/base` files beside it: no repository is
  created, no setup PR merged, no Actions run watched. The namespace, configmaps
  and Secrets are made first, since Gojira's deploy waits for the pods. A rerun
  sends nothing unless the contract or a file changed, and keeps a pin a press
  on Gojira's page moved. `stack upgrade` moves the pin in Gojira's contract.
  `examples/stack.yaml` drops its four deploy repos. An app with `deploy_repo:`
  works as before.

### Changed

- **No `gojira.version` means the newest release.** A stack file that names no
  Gojira release gets the newest tag of tenishai/gojira (read from the
  repository's tags when the profile is added or Install Gojira is pressed; a
  render only names what is already fetched). The page says which release the
  press installs and, on an installed cluster, when a newer one has been
  fetched than the one running. `gojira.version: v1.6.1` still pins one on
  purpose. `examples/stack.yaml` names none: the third thing the stranger file
  carried that had to be bumped by hand on every release.
- **The stack file stops carrying versions.** `image:` is where the install
  deploys from, a registry path with no tag; `releases:` (the old `source_image:`
  still reads) is where versions are published. On a fresh deploy repo, Install
  resolves the newest version tag at `releases:`, copies it into `image:`'s
  registry when that is another one (crane, now needed for Install too), and
  writes the pin into the deploy repo; on a rerun it keeps the pin it finds
  there, word for word. Before this, an Install press wrote the stack file's pin
  back over one a press on Gojira's page had moved (prod kobo, 2026-12-08: the
  file said v0.3.98, the page had just offered v0.3.99). `version: <tag>` pins a
  release on purpose; a tag on `image:` (the old shape) reads as that and is
  written as it is. The UI's release picker and `stack upgrade` (`--to TAG`) ask
  Gojira for the release and no longer rewrite the stack file; the picker leaves
  out the release the deploy repo pins, read by digest. The Check row for an
  unpinned app says the pin is the deploy repo's. `examples/stack.yaml` names no
  versions; a version tag is `v1.2.3` or `1.2.3`, never a bare run of digits.
  From the black-box run: `source_image:` and `releases:` that disagree are
  refused rather than one silently winning; a file that pins a digest alone
  (with `releases:` beside it) upgrades to that digest, not to the newest; a
  moved tag is refused before anything is copied.

### Added

- **The deploy repo says where releases come from.** `deploy_repo_files` writes
  `releases: <source_image>` beside `image:` (gojira#182): Gojira's app page then
  lists the releases above the running one and a press there copies and pins
  without this installer. A later Install press on an existing deploy repo adds
  the line through Gojira's setup PR; `stack upgrade` is unchanged.

- **An upgrade is one call to Gojira.** `stack upgrade` and the page's
  "Upgrade to" ask Gojira (`POST /api/v1/apps/{id}/image`, gojira#178, v1.5.0
  and later) and Gojira copies the image into its registry, writes the pin
  into the deploy repo as itself, applies, waits for the roll and records who
  pressed: no pin pull request, no Actions run, no pin line for a person to
  commit afterwards. The run still reads its receipt off the cluster (the
  deployment on the digest, every pod ready). An older Gojira without the
  route gets the pin landed from here as before, and says so.
- **The open room says so, and knows its operator** (stack#41, first two pieces).
  The kobo template said `allow_unauthenticated: true` and nothing on the page
  did. A `kobo: sign-in` row on the Check page now reads the template and says
  in words how the room will treat the people who reach it: open on purpose
  behind your port-forward (ok, with what to do before it gets a hostname),
  signed in with a named provider or behind a proxy (ok), signed in with nobody
  to administer it (warn, kobo's own boot ERROR), or a template kobo would
  refuse to boot (fail, before the crashloop). The template names a fifth
  value, `{operator}`: the Google account the profile runs as, written in as
  the room's first operator so the day it signs people in there is one.
  `docs/install.md` gains "Who may reach the room" and defines a room where the
  word first appears.

### Fixed

- **A contract key set to null removes the upstream's key.** The installer wrote
  `data_mount: null` into the deploy repo's gojira.yaml, Gojira's own render of
  that contract leaves an absent key out, so the two never read the same and
  every later Install press on the app opened one more setup pull request (one
  failed CI run and one roll each time; the prod room's move off its volume,
  2026-12-03). `null` now drops the key, at the top level and inside a mapping
  (`identity: {gsa: null}` keeps the roles and drops the account), and the
  page's `gojira.env` derivation reads the contract the same way.
### Changed

- **The example stack file installs Gojira v1.5.0** (was v1.4.0): the Gojira that
  takes the one-call upgrade above. Install Gojira fetches that tag; a profile made
  before this keeps its own `gojira.version` until its stack file says otherwise.
- **The example stack file installs Gojira v1.4.0** (was v1.3.1): the setup PR is
  merged once GitHub has judged it, gateway and agent probes wait 3 seconds, the
  runner knob is `GOJIRA_CI_RUNNER`, and a Mac install no longer reads `-dirty`
  (the provider lock knows three platforms). Install Gojira fetches that tag.

### Added

- **A release tag publishes the package to PyPI.** A new `.github/workflows/pypi.yml` runs on a pushed `vX.Y.Z` tag: it checks the tag against `pyproject.toml`, refuses a tag that isn't on main, builds the sdist and wheel with `SOURCE_DATE_EPOCH` at the commit time and runs `twine check --strict` in a `build` job with no upload token, and a `pypi` job that only downloads those files publishes them to `tenish-stack` by Trusted Publishing.

- **The add-profile form asks a name.** The stranger run (2026-11-30) met twelve boxes labelled
  with flag names and placeholders that were our own paths, and nothing on the page said what
  a stack file, a kubeconfig or a repo clone was. The form now asks a name and offers a
  cluster: the ones kubectl on the machine knows (a GKE pick fills its project, region and
  name on the profile page) or a new one. The stack file that ships with the installer, the
  Gojira clone beside it, the kubeconfig and env file paths (from the name) and the one
  gcloud account are prefilled; every box has one line saying what it is and whether it must
  exist; `--repos` is folded under "Building the apps from source"; the four things leave the
  add form (the profile page's card asks them) and stay on the settings form. The stack file
  and the env file are not asked at all (the stranger: why look at a list I cannot edit, and
  does it matter where the env file goes? It does not): a new profile reads the shipped
  `examples/stack.yaml` and writes `~/.config/stack/<name>/gojira.env`; nor is the kubeconfig:
  the machine's own for a cluster it already knows, `~/.kube-<name>/config` for one the
  install makes. Profile settings still name other files. The add form is Name, Cluster,
  Google account, and a reload no longer restores a removed box's text into the one now in
  its place (the kubeconfig path appeared in the Google account box after a pull). The
  repo-clones box (`--repos`, for developers building the apps from source) is on the
  settings form only. The Google account is a pick of the accounts gcloud is logged in as,
  the one it uses now picked (a box to type into on a machine without gcloud).
- **The four-things card speaks to a stranger.** The profile page met him with a red box
  ("needs values for {org}… or pass --set") above the card about to ask for exactly those,
  a paragraph about tokens, env files and contracts, a button that wrote "the env file", and a
  table of GOJIRA_* keys "not written yet". Now: no red box while the card asks; one sentence;
  the GitHub organization and the GCP project are picks (the orgs gh belongs to, the projects
  the Google account sees; a box to type into when the tool offers none; a saved value no
  longer listed is still offered); each box has one line saying what it is; the button says
  Save; what was written for Gojira is a folded receipt once something is. The strip names the
  apps, not the stack file's path.
- **The run page says what it is waiting on.** Between lines a run can be quiet for minutes
  (a deploy run on GitHub, a PR, pods, a bootstrap code) and the stranger could not tell a
  quiet run from a stuck one. Every wait now reports what it waits on, with the link and
  for how long, on a "now" line under the lines; it goes when the wait ends.
- **The GitHub App card speaks to a stranger.** Not red; the App is made in the organization
  the four things named, not the apps' upstream org; the key is kept "somewhere on this
  machine", not "next to your Gojira checkout"; the walkthrough is a link to the doc at the
  release the stack file names; the example's placeholder id and pem path are never shown as
  an App (a file seeded from `gojira.env.example` starts with both blank). The apps table's
  column is "Version", not "Running": it is what the stack file names.
- **Check names the org config repo kobo reads at boot.** kobo reads `<org>/kobo-config` when it
  starts and only makes one when the name answers nothing; the stranger run met a renamed,
  archived repo still answering the old name through GitHub's forward, and the room read
  another cluster's file. Check now has a row for every app whose config template names an
  `org_repo`: absent (the app's first run makes it), this install's, another install's with the
  project and cluster it names, or a rename forward, which is a stop.
- **Check names where skills come from.** None ship with kobo (the stranger run, 2026-12-01: the
  first clean bootstrap made `<org>/kobo-skills` and the catalog came up with skills=0). The row
  says skills go in that repo, that its publish workflow has no cloud identity in a stranger's
  template (`skills_publish_wif_provider` and `skills_publish_service_account` blank), and how to
  publish by hand from a signed-in machine until one is set.
- **The page before a cluster exists.** A kubeconfig with nothing to read used to be
  "unknown": no App card, no Install Gojira, though terraform would make the cluster. When
  the env file says `GOJIRA_TERRAFORM=1` and names a `CLUSTER`, the page now says "no cluster
  yet", names the project, region and cluster the install will make, and offers the App card
  and Install Gojira. A cluster the page cannot read whose env file does not say terraform
  stays unknown and offers nothing, as before.
- **One press to the end.** An app's `setup:` (`run:` a command in its pod once the pods
  are ready, `restart:` after it) is step 10 of an install: kobo's bootstrap
  (`python -m kobo_api.bootstrap`) makes the org's config repo, buckets and skills repo and
  seeds the personas, then the room restarts to read them — the two steps install.md 6 left
  to hand. It runs when the app was not fully up before the run (a fresh install, or a run that failed before it got there) and when the app is installed by name; a rerun of the
  whole file says "setup skipped". What the command prints is shown (its last lines); a
  non-zero exit stops the run with them. `door: <local>:<port>` names what the operator
  opens when the run is done: the run page's **Open** button (and the app's row) port-forwards
  the Service under `stack ui` and sends the browser there, or says why not with the command
  to run by hand; `stack install` prints the same command. `examples/stack.yaml` carries both
  on kobo; install.md's steps 5–7 are one press.
- **The page asks four things.** A stranger's stack file is no longer copied and edited:
  `examples/stack.yaml` and the kobo template carry `{org}`, `{project}`, `{region}` and
  `{cluster}`, and the profile fills them (`--set name=value` on the command line). The
  profile page shows one card for the four until Gojira is installed; one press saves them
  and writes the install's `gojira.env` from them and from the stack file: project, region
  and cluster; `GOJIRA_GRANTABLE_ROLES` as the union of the roles the apps' contracts ask
  for (read from the upstreams on GitHub, the stack file's `contract:` over them);
  `GOJIRA_GRANTABLE_CLUSTER_ROLES` the same; `GOJIRA_ENVIRONMENT_CLUSTERS`; terraform on.
  A file not there yet starts from the Gojira checkout's `gojira.env.example`, so every knob
  keeps its doc; a rewrite keeps what the App card wrote. The card reads the file back, never
  a form's memory. A `template:` file is filled with the same four, plus `{app_id}` from the
  env file and `{installation_id}` read from GitHub with the App's key, so kobo's config
  template has nothing to type into either. `stack env` is the command-line verb for the
  write.
- **Runs outlive the page.** Every run is a file under `runs/` beside the profiles file,
  written as it goes; a restarted `stack ui` lists every run with its lines and how it
  ended. A run the UI stopped under shows as failed with one line saying to press again.
- **A missing file is a pause, not a stop.** A `file:` or `template:` source whose file is
  not there yet pauses the run: the page shows a card with the path and what the file is
  for (never its contents) and a Done button; the CLI says the same and polls. The run
  continues when the file appears and stops only after an hour. Check says "not there
  yet" instead of failing.
- **A stack file for a stranger, and the path to it.** `examples/stack.yaml` deploys the
  stack from published images (litellm-deploy, cabal and kobo on ghcr, pinned by digest)
  into deploy repos of your own org; `examples/stack/` holds its two config files;
  `docs/install.md` goes from an empty project through Gojira to the room, naming the
  two pauses that are yours. The installer reads an upstream's `k8s/base`, `gojira.yaml`
  and cluster objects from GitHub when no clone is under `--repos`, so nothing is cloned.
- **The stranger's file is the whole stack, every image a release.** liminal joined
  `examples/stack.yaml` the day tenishai/liminal published an image (v0.12.0); cabal moved
  to v0.5.2, whose image carries liminal's client (0.5.1's refused the `[liminal]` block
  the identity file already had); litellm-deploy is pinned to its first release, v0.1.0,
  and the kobo template's runtime to daedalus-runtime v0.10.0, the first published. Every
  `image:` line now carries a digest, and a test keeps it so.
- **A merge the repo's rules refuse waits for the approval and continues.** The installer
  says so with the link, retries its own merge on every poll, and goes on when the merge
  lands; gh failing to reach GitHub is still a stop. A provision that fails twice names
  the app's page on Gojira.

### Changed

- **The Gojira checkout is fetched, not asked for.** The stack file names the release
  (`gojira.version`, a tag of tenishai/gojira); adding a profile fetches it once into
  `~/.cache/stack/gojira/<version>`, and Install Gojira, the App card and the env form read
  from there. The "Gojira checkout" box leaves the add form (a developer's own checkout is
  still `gojira_repo` in the settings form, and the repos dir's clone still wins); the
  quickstart loses its `git clone … ../gojira` line. A render never clones; a press that
  needs a fetch that failed says so.
- **The README reads first.** It opened with "onto a running Gojira" and `make install`
  in gojira as step one, the order before the page existed. It now opens with the
  quickstart as the guide has it (clone, sync, Gojira beside it, `stack ui`), the profile
  and the four things, the buttons in order, and the one prerequisites list by reference
  to the guide's table. The Buttons section names Install Gojira and Open; the pip line
  for a package nobody has published is gone.
- **Licence: MIT**, with the licence, NOTICE and community files a public repo
  carries (CONTRIBUTING with the DCO, SECURITY, CODE_OF_CONDUCT, SUPPORT,
  templates). (#19, #23)
- **CI runs on GitHub-hosted runners only**, with a `ci` summary job a branch
  ruleset can require. (#22)
- The litellm deploy repo is `tenishai/litellm-deploy`. (#21)

### Added (since the first install, 2026-10-08)

- `stack upgrade`: mirror a release image, land the pin by PR or push, wait for
  the roll; a `data_mount` app needs `--yes`. (#13)
- `stack ui`: profiles, Check, Install/Upgrade with live lines, a per-app release
  picker. (#17) Install waits for the post-setup-PR roll. (#19 slice 1)
- `image:` apps with installer-written deploy repos; `base_files`; `stack install
  <file> [app…]`. (#10, #14, #15)
- Preflight: refuse a kube context without a Gojira; retry a failed provision;
  open the cabal tunnel on demand; watch the dispatched run. (#4, #6, #8)

### Fixed

- **The dogfood kobo says its open room is on purpose.** `examples/dogfood/kobo-config.template.yaml`
  had an empty `iap_audience` and no `allow_unauthenticated`. The next kobo release turns the
  boot ERROR for that into a refusal to start, so a room built from the template would not come
  up after the upgrade. The template sets the line, as `examples/stack` already does.
- **The stranger's kobo says its open room is on purpose.** `examples/stack/kobo-config.template.yaml`
  left `allow_unauthenticated` unset beside an empty `iap_audience`, so kobo 0.3.86 logged an ERROR
  at every boot (its issue #198: an open room must never be silent). The template sets it, with the
  line to swap for `iap_audience` behind a sign-in proxy.
- **Install Gojira was gated on a checkout the stranger no longer has.** Since the release is
  fetched at `gojira.version`, a new profile has no `gojira_repo`; the page still required one
  for the button and said "Set the profile's Gojira checkout". The env file is the only gate.
- **A kubeconfig with nothing to read passed as an empty cluster.** The page probed one
  namespace and took kubectl's "no" (really "connection refused": the stranger's
  `~/.kube-<name>/config` is not there until terraform writes it) for a readable cluster
  with no Gojira, and offered to install onto a cluster that did not exist. The page lists
  the namespaces first; a cluster that cannot be listed is "no cluster yet" when the env
  file says terraform makes it. Check says the same in plain words ("no cluster yet:
  Install Gojira makes <cluster> in <project> (<region>)") instead of failing with a
  KUBECONFIG riddle.
- **The stranger's kobo had no switchboard.** The kobo config template named the tool gateway but
  not cabal (`cabal_url`, `agent_endpoint_template`), so a shared thread between two agents would
  have said "the switchboard is not configured". Both are in the template now.
- **A restart was cut off at sixty seconds.** `restart` asked kubectl to wait five minutes for
  the rollout and the wrapper around kubectl allowed sixty; cabal's pod was Pending for a node
  on Autopilot and the run stopped with "did not answer in 60s". The wait now gets the time
  it asks for.
- **Every press rewrote one deploy-repo file and provisioned again.** Each upstream's
  `k8s/base/deployment.yaml` carries an arm64 node selector from the dogfood; Gojira's setup
  PR strips it (placement is Gojira's), and the installer copied the upstream's file back on
  the next press, so every rerun re-provisioned every app. A base file the deploy repo already
  has is Gojira's now and is left alone; `gojira.yaml` stays the installer's; a base file the
  repo lacks is added.
- **kobo's cabal token stopped the install on cabal 0.5.2.** `cabal-token:service:kobo:operator`
  asked cabal to mint a long-lived operator token, which cabal 0.5.2 refuses (its #403: "use
  bootstrap or POST /auth/renew"); the old `cbl` path had hidden it. Scope `operator` is now
  the operator token the run logged in with at bootstrap; the stranger's cabal identity sets
  `operator_token_ttl_seconds` to 90 days, since kobo holds that token and does not renew it.
  A configmap whose file changed (cabal's identity here) is updated and its app restarted to
  read it, where "exists" used to leave the old one in place.
- **The App card stored the key's path as typed.** `~/tenish-room.pem` passed Done (Python
  expands `~`) and stopped install.sh with "pem not found at ~/tenish-room.pem" (a shell
  string). The card stores the full path, and Install Gojira rewrites a `~` path it finds
  in the file before running, saying so on a run line.
- **The stack file named a place for the App's key.** `file:~/.config/stack/github-app.pem`
  while the App card had stored the key's real path; Install would have paused asking for a
  copy. A `file:` path may say `{app_pem}`: the key wherever the App card put it
  (`GOJIRA_GITHUB_APP_PEM` in the env file), read when the run and the Check need it. The
  shipped stack file says so.

- **"rolled" meant the old pod.** A roll's done check read the deployment's image (already the
  new digest once CI applied it) and counted every ready pod in the namespace; under Recreate
  the old pod reports ready while it terminates, so kobo's upgrade on prod (2026-11-30) said
  "rolled, 1/1 pods" while the new pod was Pending and the deploy run still in flight. Done is
  now the deployment's own live pods, each ready on the new image; a pod being deleted is not
  counted anywhere, including the install's "N/N pods ready".
- **The current kube context was offered as `*`.** `list_contexts` read the first column of
  kubectl's table, where the current context is marked with a star; it reads `-o name` now.
  Both picks (the env form's CLUSTER and the new add-profile form) carried it.

### Removed

- **`cbl`.** The installer made two calls through cabal's command-line client: trade the
  bootstrap code for an operator token, and mint the service tokens liminal and kobo hold.
  Both are HTTP calls to cabal through the port-forward the installer already opens, so it
  makes them itself (`HttpCabal`). The `--cbl` flag, `$STACK_CBL`, the profile's cbl box and
  the preflight row are gone; a stranger no longer builds a cabal venv for a binary called
  twice. The token lives in the run and is written nowhere.

