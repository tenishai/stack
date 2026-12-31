# What was done by hand: an install moves to agentgateway and stops needing a settings repository

A design record for the installer: what two running installs (one production, one dev) needed done by hand between 2026-12-25 and 2026-12-29, written down so the installer can take the steps over. Each item ends with where it stands: done in the pull request that added this record, or still an ask. Versions: kobo 0.3.137 to 0.3.139, bab 0.4.56, runtime v0.19.1, Gojira v1.10.6, agentgateway v1.8.1.

Each item says what a person did by hand and what the installer does, or could do, instead.

## 1. The tool gateway (agentgateway) is not something the installer knows

By hand:

- Copied the controller and proxy images into the install's registry, by digest.
- `helm upgrade --install` for the CRD chart and the controller chart, with a values file that points at the copied images.
- `kubectl apply -k` of three files: two namespaces, the Gateway (its Service a ClusterIP), and a Role that lets the room write in its own gateway namespace only.

**Done since, in a later pull request.** The stack file has an optional `tool_gateway:` block: the images by digest, the charts in their order, a folder of objects, and the namespace whose pods to wait for. `stack install <file> tool-gateway` installs it alone, and changing the block and installing again is the upgrade ([install.md](install.md)). The example stack files do not carry the block yet: the gateway needs the permission service beside it (item 2), and that needs a database. The exact images, charts and objects are in "The whole of it" below. What this item said when it was written: agentgateway as a piece the installer can install and upgrade. The stack file's apps are things Gojira runs from an image and a contract; this one is two helm charts and three cluster objects, and the installer has no hand for helm today. It wants a piece of its own, optional like the others, and the room's four settings and the permission service's two (items 2 and 3) belong to that piece.

## 2. The permission service needs two settings for the gateway

By hand: added `BAB_PROXY_TOKEN_AUDIENCE=agentgateway` and `BAB_TOOLS=<the tool sets to serve>` to the deploy contract, then pressed Run setup again in Gojira.

**Still an ask**, with item 1: the example stack file has no permission service app yet. When it does, its contract carries both settings whenever the gateway piece is installed, so an Install press does not write the contract without them. The permission service keeps its data in two Postgres databases, so it joins the examples after the installer can make a database.

## 3. The room is told about the gateway by four settings, and reads settings only at start

By hand: set `agentgateway_url`, `agentgateway_namespace`, `agentgateway_gateway`, `agentgateway_listener`, then `kubectl rollout restart` of the room and its worker. The room then moved every agent in two passes without help.

Later, by hand again: took the first gateway's four settings out in two steps (its address first, then its admin address, config repository and namespace), with a room restart after each. After the first step the room rewrote each agent's files once and each agent restarted once. After the second nothing restarted.

**Done in this PR**, for the restart: `stack config <file> kobo --write` writes the changed settings and restarts the room (item 4). The four settings themselves wait for item 1.

## 4. The room's settings were moved out of the settings repository, by hand, into its config Secret

kobo 0.3.139 runs with no settings repository when its own file names the skills and personas storage. To get there on an existing install:

- A script read the config Secret, laid every setting of the repository's `org.yaml` into it, took `org_repo` out, saved the old Secret beside it, wrote the new one and restarted the room.
- Before writing, the same merge was checked inside the room's pod with the room's own code: the settings from the one merged file had to equal the settings the room had that day, all of them, or the script stopped.

Where each part stands:

- **Done in this PR.** The example room template no longer names `org_repo`: every setting lives in the template, and Check has a row that says the room runs on its own settings, or which catalog is blank. The check for a settings repository stays for a template that still names one. kobo's bootstrap still makes `<org>/kobo-config`; the room does not read it. Stopping the bootstrap from making it is a change in kobo, not here.
- **Done in this PR.** A way to write the room's config again from the template on an install that already runs: `stack config <file> [app] [--write]`. Template in, each key it leaves as `<SOMETHING>` kept from the running file, keys only the running file has kept, app restarted. Command line only; a button on the page is still an ask.
- **Done in this PR.** The runtime in both example templates is v0.19.1 (item 5).
- **Still an ask.** The example template still names the first tool gateway (`liminal_url`), because that is the gateway the example stack file installs, and it sets no model gateway. Both follow items 1 and 7.
- **Not touched.** The dogfood template. It belongs to a running install whose settings repository may hold values the template does not; moving it is the hand move described above, by the people who run it.

## 5. The runtime every agent runs on

By hand: copied the runtime image into the install's registry by tag and digest, changed the pin in the settings file, restarted the room, pressed Update every agent. On an install that builds agent images this was one build per agent, about ten minutes for thirteen agents.

From kobo 0.3.139 the pin is set on Admin, Services, Change runtime and kept in the room's database, so only the image copy is left by hand.

**Done in this PR**: the example templates pin v0.19.1 by digest. **Still an ask**: a release picker for the runtime that copies the image, as the app pages already do for apps.

## 6. Gojira was upgraded by hand

By hand: copied the image, patched the `gojira-install` ConfigMap's version and the Deployment's image. Gojira's Clusters page has a card that does this; it was not used, so Gojira holds no record of who upgraded it or when.

**Nothing to do.** Use the card.

## 7. The model gateway is a folder of files

By hand, earlier and unchanged here: a namespace, a service account, a config and a Deployment applied with `kubectl apply -k`, plus a database and a Secret made once.

**Still an ask.** The model gateway as a piece the installer knows.

## 8. A stored credential had to be typed again

One vendor connection's credential was stored in the first gateway's form. The move needed it entered again. kobo 0.3.138 added Replace on every connection that takes something typed, so this is a page action, with no grant lost.

**Nothing to do.**

## 9. Agents that run their own code

Two agents on this install run their own code instead of the runtime. One of them cloned repositories with a token from the first gateway. Its code had to change to ask the new gateway (an MCP session, the agent's own token from a mounted file, tool `github-clone_clone_token`).

Two things went wrong that a note in the docs would have prevented:

- The new gateway names repositories in full (`<org>/<repo>`); the first gateway gave bare names. The agent's start-up check compared the two and stopped.
- The room had already closed that agent's clone tool on the first gateway when the tools moved, so going back to the old code could not start a pod either. The running pod had only kept going on clones already on disk.

**Still an ask**, in kobo's guide rather than here: the guide for connected agents says both, and the room's page for such an agent says when its old route has been closed.

## 10. The switchboard's config still named the first gateway

The switchboard's identity file had a block for the first gateway and one stock persona with that gateway's tools. Taking both out is a ConfigMap write and a switchboard restart, by hand.

**Still an ask**, with item 1: the example switchboard file keeps its first-gateway block while the example installs that gateway.

## What an install no longer needs after this

- A settings repository for the room.
- The first tool gateway app, its config repository and its namespace, once its log has been quiet for two days.

## The whole of it: what a working tool gateway consists of

Added on 2026-12-31. The items above say what was done; this part says exactly what, so the steps can be repeated on a new install and so the installer's pieces can be checked against it. It is taken from the files the two installs applied.

### Before the gateway

- The Gateway API kinds (Gateway, HTTPRoute, GatewayClass) must already be on the cluster. Both installs run on a managed cluster that serves them, so nothing was applied. A cluster without them needs them first. (An Autopilot cluster, which Gojira's terraform makes, has them.)
- Version floors, in the order they were met: Gojira v1.10.6 or later (the first with `token_mounts`); the agent runtime 0.16.0 or later, with Update every agent pressed before the room is told about the gateway; the permission service 0.4.39 or later; the room 0.3.116 or later. Used: permission service 0.4.56 and 0.4.57, room 0.3.137 to 0.3.141, runtime v0.19.1.
- The room's service account reads the cluster's token issuer discovery (`/.well-known/openid-configuration`, `/openid/v1/jwks`). Both installs rely on the cluster's default binding for it.
- No network policy was added. On a cluster that denies by default, agents need to reach the gateway on 8080 and the gateway needs to reach the permission service.

### The gateway itself, in order

1. Two images copied into the install's registry by digest:
   - controller: `cr.agentgateway.dev/controller@sha256:3020537a8a54041b7fdfe011e1510d24956056ca82788beb72e9e2643f465813` as `agentgateway-controller:v1.8.1`
   - proxy: `cr.agentgateway.dev/agentgateway@sha256:d6298255637ec9712b02287d7eb097dc419dd2093b0946567714b51838b9b695` as `agentgateway:v1.8.1`
2. Two helm charts, version v1.8.1, namespace `agentgateway-system`:
   - `helm upgrade --install agentgateway-crds oci://cr.agentgateway.dev/charts/agentgateway-crds --version v1.8.1 -n agentgateway-system --create-namespace` (no values)
   - `helm upgrade --install agentgateway oci://cr.agentgateway.dev/charts/agentgateway --version v1.8.1 -n agentgateway-system -f values.yaml`
   - the values file, whole:
     ```yaml
     image:
       registry: <the install's registry>
     controller:
       image:
         repository: agentgateway-controller
         tag: v1.8.1@sha256:3020537a8a54041b7fdfe011e1510d24956056ca82788beb72e9e2643f465813
     proxy:
       image:
         repository: agentgateway
         tag: v1.8.1@sha256:d6298255637ec9712b02287d7eb097dc419dd2093b0946567714b51838b9b695
     ```
   - then: the controller's Deployment has rolled, and GatewayClass `agentgateway` shows Accepted.
3. Objects, applied as one folder:
   - Namespace `tool-gateway` (the gateway runs here).
   - Namespace `kobo-tools` (the room writes here), labelled `tools-gateway: allowed`. That label is what admits the room's route to the listener.
   - `AgentgatewayParameters` `tools` in `tool-gateway`: sets the gateway's Service type to ClusterIP, so it is reached from inside the cluster only.
   - `Gateway` `tools` in `tool-gateway`: class `agentgateway`, parameters `tools`, one HTTP listener named `internal` on 8080 that allows routes from namespaces carrying the label above.
   - Role and RoleBinding `kobo-tool-gateway` in `kobo-tools`, for the room's service account (`kobo/kobo`): secrets (get, list, create, update, patch); httproutes (get, list, create, update, patch, delete); agentgatewaybackends and agentgatewaypolicies (the same six).
4. Checks after the apply: the Gateway shows Programmed, one proxy pod is ready, and the Service `tools` is a ClusterIP. If the Service is anything else, delete the Gateway and stop.

### The read-only page (optional; nothing an agent uses depends on it)

- A third image by digest (an unprivileged nginx).
- A sidecar on the gateway's pod (added through the parameters object's `deployment:` block) that listens on its own port, answers GET only and passes three paths to the gateway's admin port; a ConfigMap for it; a Service for it. Adding the sidecar later restarts the gateway's pod once.
- A second small Deployment with its own ConfigMap and Service that the install's front door points at, with the operators allowed by address; a certificate, a DNS name and sign-in in front of it, made the way the install makes its other front doors.
- One room setting, `agentgateway_ui_url`, so Admin, Services links to it.

### The permission service (bab)

- Storage: Postgres only (a laptop switch allows SQLite, not for an install). Two databases, its own and its authorization store's, owned by one user. Both make their own tables at first start.
- Its authorization store (OpenFGA v1.22.0) runs beside it: one Deployment and Service in the same namespace, an init container that migrates at every start, a preshared key. The permission service finds or makes its store and writes the model at start, so nothing is set up beforehand. The Deployment ships in the permission service's own `k8s/base`, so it comes with the app.
- Secrets, names only: `bab-secrets` (`BAB_CONSOLE_TOKEN`, `BAB_DATABASE_URL`, `BAB_FGA_TOKEN`); `openfga-secrets` (`OPENFGA_DATASTORE_URI`, `OPENFGA_AUTHN_PRESHARED_KEYS`, the same value as `BAB_FGA_TOKEN`); and in the room's namespace the console token again, read by the room as `KOBO_BAB_TOKEN`.
- Settings in its contract: `BAB_PROXY_TOKEN_AUDIENCE=agentgateway`; `BAB_TOOLS` (the tool sets it serves itself: any of `aws`, `gcp`, `azure`, `k8s`, `github-clone`, `okta`, `gworkspace`, `fastly`; an unknown name stops the start, a name whose vendor is not connected lists nothing); `BAB_FGA_URL`, `BAB_FGA_STORE_NAME`, `BAB_CATALOGUE=catalogues/room.yaml`, `BAB_ROOM`, `BAB_IDENTITY=tokenreview`, `BAB_TOKEN_AUDIENCE`, `BAB_PORT=8080` (pinned: a Service named after the app injects a variable of the same name), the two reviewer team names, `BAB_GCP_AGENT_ACCOUNT`, and the four secret-store settings (all four or none).
- On the running installs `BAB_TOOLS` went on in a second step, after the room had moved every server. A new install sets it from the start.
- Identity: its Kubernetes service account bound to one cloud identity; ClusterRole `bab-tokenreview` (create tokenreviews), which must be on Gojira's list of cluster roles an app may ask for before Gojira is installed; a caller entry in the secret store and the label that marks its namespace as a caller.
- The upstream contract still names the first gateway as a caller (`BAB_GATEWAY_SERVICE_ACCOUNT`). Both installs took the line out. A new install's stack file removes it in the app's contract.
- On an install where the app has its own deploy repository, a contract change lands only after Provision is pressed and the setup pull request is merged, and the image pin may fall back to an older one in that pull request: read it before merging.
- The `k8s` tool set needs three cloud roles on the cluster's project that nobody held; without them it lists nothing.

### The room

- Four settings turn the gateway on: `agentgateway_url` (`http://tools.tool-gateway.svc.cluster.local:8080/mcp`), `agentgateway_namespace` (`kobo-tools`), `agentgateway_gateway` (`tool-gateway/tools`), `agentgateway_listener` (`internal`). Optional: `agentgateway_ui_url`.
- The gateway reaches every server through the permission service, so the room also needs `bab_url`, `bab_service_account`, `agents_group` and the console token.
- The first gateway's four settings, by name: `liminal_url`, `liminal_admin_url`, `gateway_config_repo`, `gateway_namespace`. Taken out in two steps with a restart after each: the address first, then the other three. After the first step each agent's files were rewritten once and each restarted once; after the second nothing restarted. A new install never sets them.
- The room reads settings only at start. Restart the room and its worker, both.
- What the room then writes in `kobo-tools`, all labelled as its own and pruned only by it: a Secret holding its kept targets and grants; one HTTPRoute on the listener at `/mcp`; one backend with a target per server; a policy that checks each caller's token (audience `agentgateway`, the cluster's signing keys written inline and read again at every write); a policy that admits nobody by default; and one policy per agent that has a grant.
- What the room does per agent, without help: adds a token mount to the agent's deploy file (one restart); on the next pass, once the pod holds the token, writes the gateway's address into the agent's bundle (one restart); once every room-built agent has moved, puts every connected server on the gateway in one pass. The worker's pass runs every five minutes. A new agent in a room that already names the gateway is born with both.
- How the move was checked: every agent's grants and targets were written to a file before, after, and 70 minutes after the first gateway's settings came out, and the three files compared equal.

### The other pieces the move touched

- The switchboard's identity file lost two blocks: `[liminal]` and `[personas.archivist.mcp]`. A ConfigMap write and a restart.
- The secret store's config: the room caller's namespace list no longer names the first gateway's namespace; one install also removed the first gateway's team entry. A ConfigMap write and a restart.
- The first gateway itself: scaled to nothing for two quiet days, then its app deleted in Gojira (which removes its namespace and identity), its entry taken out of the stack file, and its config repository archived.

### The model gateway (item 7), in full

- A LiteLLM proxy with its own database, separate from the model proxy the switchboard uses. Image `litellm-database` v1.83.14-stable, by digest.
- Objects: a namespace, a service account bound to the install's cloud identity, a ConfigMap (no models in the file: the room adds them through the admin API and they are kept in the database), a Deployment of two, a Service, a disruption budget and an autoscaler.
- By hand: a database and user for it; a Secret with three keys (`DATABASE_URL`, `LITELLM_MASTER_KEY`, `LITELLM_SALT_KEY`; the salt key must never change after first start); the identity binding; the model role on the model project.
- Two room settings: `models_gateway_url` and `models_gateway_master_key_secret` (`<namespace>/<name>`), with `vertex_project` and `vertex_location`.

## Done by hand after 2026-12-29

- The room's key for stored secrets (`KOBO_ROOM_KEY`), made once and kept in the secret store; and `vertex_location: global`.
- The read-only page on the second install (above).
- The secret store's config change (above).
- Monitoring: the dashboards moved to a newer image for Gojira's monitoring job (a line in Gojira's install ConfigMap, lost on a reinstall unless the operator's env file carries it); two settings on the metrics store so a dashboard's many queries are not refused; a dashboard refresh per agent.
- The permission service 0.4.57: an approved write permission has no end date.
- The room 0.3.140: an agent that runs its own code is offered one pull request that takes the first gateway's address out of its deploy file.
- The room's settings repository emptied and archived.
