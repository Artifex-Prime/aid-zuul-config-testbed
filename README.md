# aid-zuul-config

Zuul's trusted config project for AIDepartment (AIDepartment#1341, #1344, #1346): the pipelines, the base job, and
the jobs with secrets and their secrets (AIDepartment#1351). AIDepartment's own jobs are not here: they are in AIDepartment's
`ci/zuul/`, which says how the two fit together (its `ci/zuul/README.md`).

| Path | What |
| --- | --- |
| [`zuul.d/pipelines.yaml`](zuul.d/pipelines.yaml) | `check`, `check-external` and `gate`, reported as check runs of the App `aid-zuul`, and `hold`, which takes a pull request out of `gate` and reports nothing. AIDepartment's `ci/zuul/gate.md` says how `gate` and `hold` do what Mergify does. `post` after a merge, and `periodic-0200` and `periodic-0300` at 02:00 and 03:00 UTC, all post-review (AIDepartment's `ci/zuul/publish.md`) |
| [`zuul.d/jobs.yaml`](zuul.d/jobs.yaml) | `base`, every job's parent: one build node, a 2-hour timeout, the checkout, and the build's logs kept (AIDepartment deploy/zuul/web.md) |
| [`playbooks/base/`](playbooks/base) | the base job's playbooks, the staging and rehearsal nodes' resets, those two nodes' pinned SSH host keys (`node-host-keys.yaml`, AIDepartment#2695) and each pod node's memory record (`memory-start.yaml`, `memory.yaml`) among them |
| [`zuul.d/project.yaml`](zuul.d/project.yaml) | this repository's own `check`, which validates a pull request here and runs nothing |
| [`zuul.d/vm.yaml`](zuul.d/vm.yaml), [`playbooks/vm/`](playbooks/vm) | the release gate's VM starts (AIDepartment#2695): `aid-gate-start-staging` and `aid-gate-start-rehearsal`, node-less, start the staging or rehearsal node's VM with a lease and wait until it answers SSH, before that node's job, whose setup needs it running. Every reset of those VMs is leased (`?for=<seconds>`), so outside a release they hold no memory, even after an abandoned gate |
| [`zuul.d/release.yaml`](zuul.d/release.yaml) | `aid-release-credentials`, the release's credential check, and where it runs: `post` for AIDepartment |
| `zuul.d/secrets.yaml` | the secrets, each encrypted for this project's key by AIDepartment's `deploy/zuul/encrypt-secret.sh` |
| [`playbooks/secrets/guard.yaml`](playbooks/secrets/guard.yaml) | the pre-run of every job with a secret |
| [`playbooks/release/`](playbooks/release) | the release's credential check: a token of the App `aid-release`, made, checked and revoked |
| [`zuul.d/publish.yaml`](zuul.d/publish.yaml) | what publishes from AIDepartment's `main` (AIDepartment#1350): `aid-publish-apps`, `aid-release` and `aid-publish-images` for `post`, on the post node, and `aid-nightly-report` for the periodic pipelines. They run for AIDepartment from step 4 of AIDepartment's `ci/zuul/publish.md`, "Turning it on", and publish nothing while its `ci/publisher` names Actions |
| [`playbooks/publish/`](playbooks/publish) | their stages: AIDepartment's script for the job, one stage per playbook, each with only the credentials it uses (`stage.yaml`) |
| [`playbooks/nightly/`](playbooks/nightly) | the nightly's result, to AIDepartment's `ci-nightly` issue |
| [`tests/`](tests) | the tests of the release's credential check, of the guard, of the staging and rehearsal nodes' resets and of the publishing stages ([Tests](#tests)) |

## Trusted

This repository is the security boundary of AID's CI (Kristóf's decision on AIDepartment#1346): what is in it decides
what every job may do and see. Only a config project may define pipelines, a job with no parent and the providers of
build nodes; its playbooks run outside the sandbox that untrusted playbooks get, and see the secrets it defines. So
Zuul never runs a proposed change to it: a pull request here is checked for configuration errors, and takes effect
once it is merged, when Zuul loads `main` again.

AIDepartment is an untrusted project: a pull request there that adds or changes a job runs it on itself, but it can
define no pipeline and no base job, and Zuul refuses either with a configuration error.

## Changing it

- **Never merge here yourself, and never push to `main`.** `main` is protected: a change is a pull request, reviewed
  by the other bot, and merged by the orchestrator. Nothing merges into it automatically, Zuul included: an approved
  pull request here enters `gate`, which has no jobs for it, so `aid/gate` goes from queued to skipped and nothing
  merges (AIDepartment#1660).
- **Test it first on AIDepartment's test bed** (its `ci/zuul/README.md`, "The test bed"): it runs Zuul with a copy of
  this repository's branch as the config project and AIDepartment's jobs as the untrusted project, and checks that the
  layout loads and that AIDepartment's pull requests still run speculatively. Link the run in the pull request.
- Run the tests ([Tests](#tests)) for a change to a playbook or the helper beside it, and put their output in the pull
  request. Nothing runs them for you: Zuul's `check` here only loads the configuration.
- Zuul's `check` on the pull request reports a configuration error, if any, before the merge.
- After the merge, `curl <zuul-web>/api/tenant/aid/config-errors` is empty if it loaded.

For a dedicated ThunderBox CI node maintenance window, follow the
[automatic admission procedure](maintenance/README.md).

## Nightly admission (AIDepartment#2051)

The periodic pipelines use high precedence and gate uses normal: once a running compute
job releases its slot, the nightly queues ahead of new gates. Gate capacity stays
unchanged during the day. `zuul.d/nightly.yaml` adds a node-free clock dependency;
its `zuul.child_jobs` skips the off-hour compute job before allocation. The reporter
stays independent, uses the same clock helper, and reports `START_TIMEOUT` if
the SQL build start is absent or later than one hour after the scheduled slot.
The result deadline remains 110 minutes after the reporter starts, roughly at
the scheduled slot; a later compute start leaves less time before a missing-result
report, while the compute job keeps its own two-hour timeout. No credential
is acquired until after that wait.

After independent review, the orchestrator merges this config and checks the loaded
layout for both timers: inspect the frozen `aid-nightly` job and confirm that its
dependencies retain `aid-nightly-clock` after merging the trusted and untrusted
project variants; off-hour compute SKIPPED with no node request, matching-hour
compute admitted ahead of queued gates, and a missed start reported to `ci-nightly`.
No provider, quota or live cluster change is part of this patch.

## The build node

`zuul.d/providers.yaml` allocates disposable Kubernetes pods for `aid-check-pod-node`, `aid-gate-pod-node` and `aid-post-pod-node`
(AIDepartment#1698). The check provider has four pod slots (AIDepartment#2558; three since AIDepartment#1862, #1885), gate and post one each; every provider has `reuse: false` and a separate connection/namespace:
`aid-check-pods` / `zuul-nodes`, `aid-gate-pods` / `zuul-gate`, and `aid-post-pods` / `zuul-post`. Provider and label names are distinct from the retired static nodes (AIDepartment#1754). Post-review publishing stays on the post identity and never uses the PR node's farm credential.

AIDepartment's pinned launcher adds fixed-namespace support to Zuul 14.3's Kubernetes driver. The admin-owned
`PodTemplate/job-node` supplies the checked image, resource budget, security, mounts and service account. The
provider's `spec: {}` satisfies the upstream label schema; the launcher never uses it as a job-controlled pod spec.
The launcher can create/delete pods and read the template in the three bounded namespaces, but cannot create
namespaces, modify policy/RBAC/templates, or read Secrets. The namespace quotas admit four check pods (three until AIDepartment#2558) and one gate and one post pod, matching each provider's limit; jobs queue in
Zuul. Pods and their homes/processes are deleted after every job. Shared caches are read-only to jobs.

The Docker staging VM stays on `aid-nodes`' static provider as `aid-staging-node`: the base job resets its snapshot
before and after each job (AIDepartment#1655). It does not share Kubernetes nodes or identities.

Coordinate deployment with AIDepartment's `ci/zuul/disposable-nodes.md`; only clean, merged main commits may be
applied to live infrastructure. Do not activate these providers until the launcher, fixed connections, templates
and RBAC are deployed. Before a driver switch, pause admissions, drain jobs and retire retained static
requests/nodes under Zuul coordination locks, using the static lifecycle after confirming no owner and no static pod.
Scaling a controller to zero is insufficient. Never alias the retired labels or send a StaticProviderNode through
Kubernetes cleanup. AID's runbook records the exact #1754 incident IDs, ownership checks and original-range retry.
History: config #31 and AID #1756 merged on 2026-11-17, config first and then AID's updated gate nodeset, with old
AID gate-image jobs drained between the two merges; #1754 and #1698 closed the same day. Remaining migration work
follows AIDepartment's runbook, [`deploy/thunderbox/zuul.md`, "Completing the native-launcher migration (#1492)"](https://github.com/kristofk/AIDepartment/blob/main/deploy/thunderbox/zuul.md#completing-the-native-launcher-migration-1492).

`check-external` is blocked by the base job's trusted pre-run until a separate credential-free execution boundary
exists. It fails before checkout and before any untrusted pre/run/post/cleanup playbook, and tells Zuul not to retry.
The shared pod's raw projected token is readable by its job user; a conditional credential helper cannot secure that
pipeline. Do not remove the guard while external jobs could use `aid-check-pod-node`. The standard Compose test bed seeds a
fake readable farm token and proves that all four malicious hooks run in `check` and none run in `check-external`.

The executor's existing SSH key remains in its Secret; node templates mount each namespace's authorized key
and SSH host key. Only staging keeps its static provider host-key pin. The coordinated launcher overrides the Kubernetes label's kubectl default to enable SSH host-key checking.
Its real nodescan must connect and populate the executor's known_hosts before the job starts; inventory never
sets `StrictHostKeyChecking=false` for these nodes. Private keys remain in AID's keychain/Kubernetes Secrets.

## Re-registering a static node (AIDepartment#2695)

Zuul 14.3.0's launcher registers a static node once, from its label as it is then (`host-key-checking` among the
rest), under an id made of its provider, name, port and user. It keeps that record while the node stays in its
provider, whatever the label becomes, and a launcher restart or a reconfiguration doesn't change it. So a label change
reaches a static node only through a new record, in two merges in one quiet window (AIDepartment's queue `freeze`):

1. The node leaves its provider (`nodes: []`). The launcher deregisters the record and deletes it. Check that zuul-web
   no longer lists it:
   `curl -s http://zuul-web:9000/api/tenant/aid/nodes | jq -r '.[] | select(.label == "aid-staging-node" or .label == "aid-rehearsal-node") | .uuid'`
   prints nothing. Until step 2 no job gets the label.
2. The node comes back with its changed label. The launcher registers it afresh under the same id. The same command
   prints the id again, and its `state_time` is later than step 1's merge.

`tests/test_node_records.py` runs Zuul's own `_registerStaticNodes` and `_deRegisterStaticNodes` against this
configuration. In the first step both VM nodes' records are deregistered; in the second both are registered again with
their labels' `host-key-checking`.

## AID events (#1349)

`aid-events` is the native MQTT connection in AIDepartment’s common Zuul configuration. Each active pipeline reports
enqueue, start, terminal and dequeue actions to `aid/zuul/reports` at QoS 1, alongside its existing forge reporters.
It sends no returned job data. Provision the private broker, scheduler mTLS route and the AID subscriber first
(AIDepartment’s `deploy/zuul/events/README.md`); then merge this configuration and full-reconfigure. There is no job
secret involved. The adapter confirms a gate success with the finalized SQL record before announcing a merge: the
MQTT success report alone precedes Zuul’s merge confirmation.

AIDepartment#1526: the first merge of these reporters (#8) preceded the connection, and the running scheduler
unloaded `check`, `check-external` and `gate`. `aid/check` is the running scheduler's own load of a pull request's
configuration, so it must pass on the pull request before it merges. AIDepartment's `deploy/zuul/protect-config.sh`
makes `main` require it (pending: ThunderBox's step 11a).

## Jobs with secrets

AIDepartment's `deploy/zuul/job-secrets.md` has the model: each secret's plaintext is in AID's keychain, and jobs get
it only as a secret here, encrypted for this project's key. A secret is defined only here, never in AIDepartment, and a
job that names one:

- is defined here, in a file of `zuul.d/` with only such jobs and where they run (the test bed leaves those files out);
- is `final: true` and `post-review: true`, with `allowed-projects`;
- runs with `nodeset: {nodes: []}`, or on a node of its own, never `aid-check-pod-node`: the publishing jobs run on `aid-post-pod-node`
  (AIDepartment's `deploy/zuul/post-node/`), which only they name;
- starts with `pre-run: playbooks/secrets/guard.yaml`, and sets `secret_pipelines` and `secret_projects` in its `vars`.

To add or rotate a secret, encrypt it from the keychain with `deploy/zuul/encrypt-secret.sh --expect-key <the key in
job-secrets.md>`, and replace its stanza in `zuul.d/secrets.yaml` by a pull request. Zuul's `check` here decrypts it
as it loads the proposed configuration, so a stanza for another key is reported there. After the merge, the job's next
run uses it.

## Tests

[`tests/`](tests) holds the tests of the trusted code that handles a secret. They run under real Ansible, as Zuul
14.3.0 runs it (ansible-core 2.18), with Zuul's own Ansible plugins set up as its executor sets them up: its `command`
module and its callbacks, which write the build's log. They run against a stand-in for GitHub's API, with a key made
for the run. No credential is needed and nothing reaches GitHub.

Zuul's `command` module keeps none of a `no_log` task's output, not even for `register` (AIDepartment#1542): a task
whose output a playbook reads must have no secret in its arguments, and so no `no_log`. Plain Ansible keeps it, which
is why the tests run Zuul's plugins.

- `test_github_app_token.py` runs `playbooks/release/github-app-token.py`, with the key on stdin or in a file
  (`--key-file`, as the playbook gives it). It checks:
  - the JWT (RS256, the App's ID, at most ten minutes);
  - the token asked for: AIDepartment alone, `contents: write`;
  - a refusal of a lesser or wider grant, another repository or none listed, a failed read, a refused token, no
    installation, another key, a key that is not RSA, a missing key file, and an App ID that is not a number;
  - revocation after a success and after each refusal, and a failed revocation failing the check;
  - that no key, JWT or token reaches its output.
- `test_playbooks.py` runs `playbooks/release/credentials.yaml` at Ansible's highest verbosity. It checks the build's
  artifact `release-credential`; the helper's output in the build's log; the playbook's failure at the helper's task,
  with GitHub's answer in the log, when the check fails; the key's file, `0600` in a directory of its own in the job's
  `TMP`, removed afterwards; and that the key, a JWT or the token reaches neither Ansible's output, nor the build's log,
  nor the console log. It also runs `playbooks/secrets/guard.yaml`: a merged ref in its pipeline and for its project
  passes, and a change, another pipeline or another project fails without a retry. And it checks that its Ansible is
  Zuul's: a `no_log` command task registers no output. And it runs `playbooks/base/staging-reset.yaml`,
  `rehearsal-reset.yaml` (AIDepartment#2249) and `cleanup.yaml` against a stand-in for each VM's reset, and a
  stand-in sshd (paramiko) for each VM: a job with the staging or the rehearsal node posts one reset of that VM, puts
  its pinned key (`node-host-keys.yaml`) in the job's known_hosts and proves it with one strict SSH connection; a VM
  with another key, a node with no pin, or a VM that never answers SSH fails the job, and nothing runs on a VM whose
  key is not the pin. A job without either node posts and pins nothing; `cleanup.yaml` resets each VM node the job had,
  which a node's next job needs running before its first playbook (Zuul's setup); the base job resets after the guard,
  before the checkout, and again in its last post-run, marked
  `cleanup`. It also holds the configuration (AIDepartment#2695): the two VM labels alone have
  `host-key-checking: false`, `providers.yaml` has no `host-key`, the pins are those two nodes', and the rehearsal's own
  playbooks connect with `StrictHostKeyChecking=yes`.
  It also runs `playbooks/base/memory-start.yaml` and `memory.yaml` (AIDepartment#2694) with the host's
  `/proc/meminfo`, the pod's cgroup and the node's logs pointed at files of the test's own: a pod node's
  `job-memory.json` has its label, its job, the host's `MemAvailable` as the job started and ended, and the pod's
  `memory.peak`, `memory.max` and `memory.events`; a record without its start says so; the staging and rehearsal nodes
  get none; a record that can't be made fails no job; and the base job records after the output directories exist and
  in its first post-run, before the logs are stored.
- `test_release_candidate.py` (AIDepartment#2556): `playbooks/publish/release-candidate.py` binds a gate record only to
  the tree Zuul prepared and refuses another tree or shape. It writes Zuul's result file itself: every artifact named
  `aid-release-candidate` that the job's own playbooks returned (written here through Zuul's real `zuul_return`, as an
  untrusted playbook would) is removed, with a record, without one, and outside gate. `find` reads every page of
  successful `aid-gate-aid-images` gate builds until the one whose artifact has the merged commit's tree, reading a
  build whole when the list omits its artifacts, with no ceiling on the history it reads, writes nothing when the list
  ends without one, and fails rather than answer "none" when zuul-web does not page. A push that leaves `VERSION`
  alone (`--since`, the push's old head) asks zuul-web nothing; one whose old head the checkout lacks still asks. `playbooks/base/release-candidate.yaml` does the same under real
  Ansible: the record becomes the build's artifact for that job in gate after a success alone, and a forged one never
  survives. aid-release's build stage hands the record
  to the script as `CI_RELEASE_CANDIDATE_FILE`, removes one an earlier run left, and asks zuul-web nothing for a stage
  without `candidate`. `zuul_return` is a stand-in (`tests/plugins/action/`) that
  records what a playbook returns.
- `test_image_candidate.py` (AIDepartment#2593): `playbooks/publish/image-candidate.py` binds an image job's record
  (`aid-image-candidate`) only to the tree Zuul prepared, refuses another tree or shape, and removes a forged artifact
  of its name, leaving the release's name to `release-candidate.py`. The jobs it looks for are the checkout's apps with
  an image check, or the two infrastructure image jobs. `find` takes each job's newest successful gate build whose
  artifact has the merged commit's tree, reading a build whole when the list omits its artifacts. It stops at a page
  older than `ci/image-promotion.json`'s retention before the commit's time, writes an empty list when none has one, and
  fails without a retention or when zuul-web does not page. `playbooks/base/image-candidate.yaml` does it under real
  Ansible for each image job, in gate after a success alone, and for no other job. The build stage with
  `image_candidates` hands the records to the script as `CI_IMAGE_CANDIDATES_FILE`, removes ones an earlier run left,
  fails no stage when zuul-web cannot be reached, and asks zuul-web nothing for a stage without it.

- `test_playbooks.py`'s `VmStartTest` runs `playbooks/vm/start.yaml` (AIDepartment#2695) against a stand-in for each VM's reset and status and a stand-in sshd: it posts one leased reset of that node's VM, asks its status until it runs, and waits for its sshd; a VM that never runs, an sshd that never answers or another node fails the job. `test_rehearsal.py` holds `zuul.d/vm.yaml`'s two jobs to their shape and runs the rehearsal's start through Zuul's own job graph.
- `test_node_records.py` runs Zuul 14.3.0's own launcher methods for static nodes (`_registerStaticNodes`,
  `_deRegisterStaticNodes`, compiled alone from its installed source) against stand-ins for its records: a node left in
  its provider keeps its record whatever its label becomes, and this configuration retires both VM nodes' records or
  registers them afresh with their labels' `host-key-checking` (AIDepartment#2695; "Re-registering a static node").
- `test_rehearsal.py` runs `playbooks/rehearsal/` (AIDepartment#2557), the gate job `aid-gate-rehearsal`'s: its guard
  lets only that job, in gate, on a pull request of AIDepartment hold the key, and refuses (not retried) any other
  pipeline, project, job or a ref; `candidate.yaml` writes only the artifacts named `aid-release-candidate` to the node;
  `rehearse.yaml` runs a stand-in for AIDepartment's `ci/zuul/rehearse.sh` from the checkout with the artifacts and
  the findings' folder, the key `0600` for it alone and never in the output, gone afterwards whether the script removed
  it or failed, and the script's exit status the job's. The job itself is held to its conditions: final, gate's guard
  first, the secret on this job alone, the rehearsal node, and AIDepartment alone. And it runs last in a release's gate
  (AIDepartment#2695): soft dependencies on every other voting job of AIDepartment's gate, staging's among them, so only
  one release VM runs at a time beside a drained k3s node. Run through Zuul's own job graph: a job the plan leaves out
  never skips it, and no non-voting job is among them, whose failure would skip it while the gate passed.
- `test_publish.py` runs each stage of `playbooks/publish/` the same way, with a stand-in for AIDepartment's stage
  script that records what reached it: each stage's App token with only its permissions, or none; Zuul's pusher token
  in `push` alone; the release key (AIDepartment#180) in `record` alone, and none in a `record` without `signing`; each
  `0600` on the node, and gone, the App's revoked, when the stage ends, after a failure too; a
  `publish_endpoints` without a value failing before anything; and `report` only after a failure. It runs
  `playbooks/nightly/report.py`'s steps against stand-ins for Zuul's API and GitHub's issues: `decide` lets through
  only the pipeline whose time is 04:00 in Madrid, across both changes of the clock and after a wait past the other
  pipeline's time, and only while AIDepartment's `ci/publisher` names Zuul; `wait` reads Zuul's buildset API (the
  stand-in refuses the builds API's filters, as Zuul 14.3.0 does), for over an hour and to its deadline, with no
  credential; `report` closes the open `ci-nightly` issue on a pass, and opens it or comments on it otherwise. And
  `playbooks/nightly/report.yaml` under Zuul's Ansible: its App token is made only after `wait`, and revoked.
- `test_pipelines.py` (AIDepartment#2243) checks `zuul.d/pipelines.yaml`'s check-only `recheck` trigger against
  `re2` and Zuul 14.3.0's `GithubRefFilter.matchesRequiredStatuses`: bare `recheck` only, `permission: write`,
  open current head with an existing `aid-zuul:aid/check:*` check run (blocking unvouched stranger heads and
  `aid/check-external`), and no overlap with `gate`.

ansible-core 2.18 runs on Python 3.11 to 3.13:

```sh
python3.12 -m venv /tmp/cfg-tests && /tmp/cfg-tests/bin/pip install -r tests/requirements.txt
/tmp/cfg-tests/bin/pip install --no-deps -r tests/zuul-requirements.txt
PATH=/tmp/cfg-tests/bin:$PATH python -I -m unittest discover -s tests -v
```

For the disposable providers, run the schema and real SSH verification regression together, using the coordinated
AID checkout and a Python environment with the full `zuul==14.3.0` runtime:

```sh
python tests/check_providers.py --launcher /path/to/AIDepartment/deploy/zuul/server/launcher
```

This constructs actual provider labels from this YAML, negotiates SSH against a local fixture, and checks the real
launcher and executor inventory paths. No cluster or publishing credentials are used. Deploy this launcher fix
before activating the new provider connections; a schema-only pass cannot establish server authentication.

The same checker runs `provider_identity.py`: retained real `StaticProviderNode` records cannot satisfy the
new requests in Zuul's actual launcher filter or resolve to the Kubernetes provider by canonical name. It
isolates the provider and label barriers, verifies fresh pod allocations still match, and exercises drained
static cleanup with the upstream static driver. It also checks base/post/gate nodesets and the Compose fixture
against the coordinated AID checkout. An old provider name or label makes the regression fail.

It first runs `provider_pins.py` (AIDepartment#1915), which pins every provider's section, connection, label,
limits and image. It also checks each connection's namespace in AID's `deploy/zuul/server/config/zuul.conf`, and
each namespace's `job-node` PodTemplate image. The gate compute provider must run the PR node image `zuul-node`, the
check node's image. Changing any of these values in either repository makes the regression fail until its pin
changes with it.

## Native launcher only (AIDepartment#1492)

All production labels must be supplied by the native providers in `zuul.d/providers.yaml`.
There is no Nodepool service. Tenant `aid` must set `use-nodepool: false`; the tenant file is owned by
AIDepartment at `deploy/zuul/server/config/main.yaml`, rather than by this config project. Its Compose
fixture sets the same flag and checks that a job requesting an unknown label fails configuration
before any build dispatch. Keep this policy separate from provider `resource-limits` changes.

The orchestrator applies only reviewed, merged commits, then full-reconfigures and follows
[AIDepartment's migration runbook](https://github.com/kristofk/AIDepartment/blob/main/deploy/thunderbox/zuul.md#completing-the-native-launcher-migration-1492).
Disabling fallback does not convert pre-provider Nodepool requests: inventory their owning queue items,
dequeue/cancel through Zuul, verify cleanup, recheck the current head and author permission, and replay
only eligible collaborator checks. Never mutate ZooKeeper request records by hand or bypass the
`check-external` guard. Check, gate, post and staging retain their separate trust levels.

A ready node, SSH and direct remote Bazel are insufficient rollout acceptance. Require a real
Zuul-dispatched collaborator job on the loaded native provider to complete successfully; record its
head, buildset/build/log URLs, provider/node and executor start, and prove no legacy requests remain
waiting before releasing admissions. This PR authorizes no live apply; the orchestrator merges here.

## Scratch lifecycle companion (#1817)

`aid-publish-apps`, `aid-release` and `aid-publish-images` hold the job-wide
`aid-scratch-registry` semaphore through their producer/consumer stages and cleanup.
Their secret guard remains first. The following pre-run calls the installed hook's
`admit` once, with the same build UUID and `publish_root/scratch` journal used by all
stages; cleanup post-run calls AID's `scratch-cleanup.sh`, including after cancellation.
The hook is mounted on the post node from the operator-owned ConfigMap. Failed
admission or cleanup is reported, not retried or ignored.

`publish_endpoints.CI_SCRATCH_LIFECYCLE` is `"1"`, and `aid-scratch-maintenance` is
enrolled on `kristofk/AIDepartment` in `periodic-scratch` (`zuul.d/scratch.yaml`). Both
went live together, at the merge of the activation change, in a quiet window after the
merged node mounts, service and grants were applied and old producers/consumers drained.
Gate's endpoints (`CI_SCRATCH_LIFECYCLE=1` in `zuul-gate`'s `gate-endpoints`) are the
operator's, set in the same window.

`periodic-scratch` defines the hourly pipeline and `aid-scratch-maintenance` the
executor-only job. It holds the same semaphore and POSTs its own `zuul.build` to
`http://scratch-control.arc-janitor.svc:8081/admit`.

Rollback goes first, before the service is removed: remove that enrolment, and set post's
`CI_SCRATCH_LIFECYCLE` back to `"0"` (and gate's, in `gate-endpoints`). Otherwise every admission fails closed.
`tests/test_scratch.py` exercises the real Ansible/Zuul plugins with hook and HTTP
stand-ins: shared durable state, off-state, refusals and cleanup failures, maintenance
request identity, hourly scheduling and job-wide semaphore/cleanup wiring. No private
service implementation or live rollout evidence is copied into this repository.
