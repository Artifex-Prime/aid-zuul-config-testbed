# Suspend automatic admissions for a ThunderBox CI node drain

The operator coordinates the window on the maintenance issue. This directory is
outside the Zuul layout. Its patch replaces the aid tenant's three timer triggers
and its main-push `post` trigger with empty mappings. The hourly scratch job,
both nightly schedules and automatic release/publish submissions then have no
automatic admission route. The pipeline definitions and project job lists stay
loaded so existing work can finish.

## Prepare

1. From a clean checkout of trusted `main`, record its SHA and enumerate the
   current tenants and pipelines. From the admin network run the following in Bash.

   ```bash
   set -euo pipefail
   api=http://zuul-web:9000/api
   curl -fsS "$api/tenants" | jq -er '.[].name'
   for tenant in aid psionic; do
     curl -fsS "$api/tenant/$tenant/pipelines" |
       jq -S 'sort_by(.name) | map([.name, [.triggers[].name]])'
   done
   ```

   Record the baseline on the issue. For aid, expect `timer` on
   `periodic-0200`, `periodic-0300` and `periodic-scratch`, and `github` on
   `post`. Psionic uses GitHub events including pushes to its own `post`.
   Inspect any added tenant, timer or release route before using this procedure.
   Record the heads of projects enrolled in `post` so pushes during the fence
   can be reconciled.

2. Prepare a dedicated activation PR against trusted `main` and get it reviewed.

   ```bash
   git switch -c thunderbox-suspend-admissions origin/main
   git apply --check maintenance/suspend-admissions.patch
   git apply --index maintenance/suspend-admissions.patch
   git diff --cached --stat
   python3 -m unittest discover -s tests -p test_maintenance.py
   git commit -m 'Suspend aid timer and post admissions for ThunderBox maintenance'
   ```

   The staged diff must contain just the four trigger replacements in
   `zuul.d/pipelines.yaml` and `zuul.d/scratch.yaml`. If it differs or the
   test fails, refresh and review the patch before scheduling the window.
   Arrange an authorized merger and a reviewed restoration before restarting
   the node. Apply the repository's normal protected-branch process for both.

## Activate and drain

1. Coordinate the protected activation merge with the operator for the dedicated
   window. Record the merged activation commit. Follow the
   [host drain runbook](https://github.com/kristofk/AIDepartment/blob/main/deploy/thunderbox/ci-node.md#before-recreating-or-restarting-the-node)
   to hold ready PRs and pause pushes in both tenants, check submissions,
   manual enqueues (including release retries), release requests and all other
   farm clients. Schedule the trusted restoration PR's own checks around the
   drain. Preserve existing holds, including the draft psionic canary work.
2. After Zuul reloads the merged activation, require a clean tenant layout and
   the following live trigger readback. Missing pipelines also fail this check.

   ```bash
   curl -fsS "$api/tenant/aid/config-errors" | jq -e '. == []'
   curl -fsS "$api/tenant/aid/pipelines" | jq -e '
     map(select(.name == "post" or (.name | startswith("periodic-"))))
     | sort_by(.name) | map([.name, .triggers])
     | . == [["periodic-0200",[]],["periodic-0300",[]],["periodic-scratch",[]],["post",[]]]'
   ```

3. Keep producers fenced and let accepted events finish processing. A manual
   release retry can wait in a pipeline's management event queue while its
   change queue is still empty. Check a fresh status snapshot for every tenant.
   From the trusted config checkout, run:

   ```bash
   tenants=$(curl -fsS "$api/tenants" | jq -er '.[].name')
   for tenant in $tenants; do
     echo "Checking $tenant"
     curl -fsS "$api/tenant/$tenant/status" | jq -e -f maintenance/drained.jq
   done
   ```

   Require `true` for every tenant in the recorded inventory. The check requires
   zero connection events, zero tenant trigger and management events, zero
   pipeline trigger, management and result events, and no queued changes.
   Wait for any pending events and the work they admit to finish naturally.
4. Follow the host runbook to verify idle executors, released launcher requests
   and job pods, and zero queued and running farm actions. Immediately before
   restart, repeat the tenant inventory, trigger, event, change queue and farm
   readbacks with producers still fenced. Record the timestamp and results.
   Postpone on any unaccounted producer or incomplete readback. The Dec 10
   lab window remains reserved for AIDepartment#1828.

## Restore

After the operator verifies recovery and announces apply-clear, merge a reviewed
revert of the single activation commit through the same protected `main` path.
Prepare it against the current main (set `activation_sha` to the recorded merged
commit, using the single rebased or squash commit from the activation PR).

```bash
git switch -c thunderbox-restore-admissions origin/main
git revert --no-edit "$activation_sha"
python3 -m unittest discover -s tests -p test_maintenance.py
```

Resolve any conflict under review. Until recovery is verified, keep the fence
and operational holds in place. After the restoration merge, repeat the
config-errors and full pipeline inventory readbacks. Require all four original
trigger connections and the rest of the baseline. Compare the project heads
and failed deliveries with the recorded baseline. Record any missed timers,
pushes and release ranges, and coordinate necessary replay with their owners
to avoid duplicate releases. Restore clients and remove only the holds added
for this window. Record the first expected admissions and their outcomes.
