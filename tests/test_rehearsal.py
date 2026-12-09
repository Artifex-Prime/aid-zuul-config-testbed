#!/usr/bin/env python3
"""playbooks/rehearsal/ and zuul.d/rehearsal.yaml (AIDepartment#2557): the gate job aid-gate-rehearsal, which holds the
rehearsal node's Tailscale key in gate by Kristóf's decision of 2026-12-01, for itself alone."""
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, os.path.dirname(__file__))
from test_playbooks import ROOT, ansible, setUpModule  # noqa: E402,F401

GUARD = os.path.join(ROOT, "playbooks", "rehearsal", "guard.yaml")
CANDIDATE = os.path.join(ROOT, "playbooks", "rehearsal", "candidate.yaml")
REHEARSE = os.path.join(ROOT, "playbooks", "rehearsal", "rehearse.yaml")
AUTHKEY = "tskey-auth-kTESTTESTTEST-0123456789abcdefTESTTESTTEST"
ALLOWED = {"job": "aid-gate-rehearsal", "pipeline": "gate", "change": "2600", "ref": "refs/pull/2600/head",
           "project": {"canonical_name": "github.com/kristofk/AIDepartment"}}
# The stand-in for AIDepartment's ci/zuul/rehearse.sh: what reached it, and the key removed after its one use, as
# run.sh removes it, unless the test says otherwise.
SCRIPT = r"""#!/usr/bin/env python3
import json, os, stat, sys
key = os.environ.get("REHEARSAL_AUTHKEY_FILE", "")
seen = {"argv": sys.argv[1:], "cwd": os.getcwd(), "artifacts": open(sys.argv[1]).read(),
        "key": open(key).read() if key else None, "key_mode": stat.S_IMODE(os.stat(key).st_mode) if key else None,
        "time_left": os.environ.get("REHEARSAL_TIME_LEFT")}
with open(os.path.join(os.environ["TEST_SEEN"], "seen.json"), "w") as handle:
    json.dump(seen, handle)
with open(os.path.join(sys.argv[2], "verdict.txt"), "w") as handle:
    handle.write("verdict=pass\n")
if os.environ.get("TEST_REMOVE", "1") == "1":
    os.remove(key)
sys.exit(int(os.environ.get("TEST_EXIT", "0")))
"""


class GuardTest(unittest.TestCase):
    def guard(self, **zuul):
        work = tempfile.mkdtemp(prefix="rehearsal-guard-")
        self.addCleanup(shutil.rmtree, work)
        variables = {"zuul": {**ALLOWED, **zuul}}
        for name, value in zuul.items():
            if value is None:
                variables["zuul"].pop(name)
        return ansible(GUARD, variables, work)

    def assertRefused(self, **zuul):
        status, output, returned = self.guard(**zuul)
        self.assertNotEqual(status, 0, output)
        self.assertIn("holds the rehearsal node's Tailscale key, and runs only as aid-gate-rehearsal", " ".join(output.split()))
        self.assertEqual(returned, [{"zuul": {"retry": False}}], "the refusal must not be retried")

    def test_aid_gate_rehearsal_on_a_pull_request_of_aidepartment_in_gate_may_hold_it(self):
        status, output, returned = self.guard()
        self.assertEqual(status, 0, output)
        self.assertIn("may hold the rehearsal's key: change 2600 in gate", output)
        self.assertEqual(returned, [])

    def test_another_pipeline_is_refused(self):
        for pipeline in ("check", "check-external", "post", "periodic-0200"):
            with self.subTest(pipeline):
                self.assertRefused(pipeline=pipeline)

    def test_another_project_or_job_is_refused(self):
        self.assertRefused(project={"canonical_name": "github.com/kristofk/other"})
        self.assertRefused(job="aid-gate-staging")

    def test_a_ref_is_refused(self):
        self.assertRefused(change=None, ref="refs/heads/main")


class CandidateTest(unittest.TestCase):
    def test_only_the_release_candidates_artifacts_reach_the_node(self):
        work = tempfile.mkdtemp(prefix="rehearsal-candidate-")
        self.addCleanup(shutil.rmtree, work)
        home = os.path.join(work, "home")
        artifacts = [{"name": "aid-release-candidate", "job": "aid-gate-aid-images", "metadata": {"tree": "t" * 40}},
                     {"name": "logs", "url": "http://logs/x"}]
        status, output, _ = ansible(CANDIDATE, {"zuul": {"artifacts": artifacts}, "ansible_user_dir": home}, work,
                                    inventory="rehearsal,")
        self.assertEqual(status, 0, output)
        with open(os.path.join(home, "zuul-output", "logs", "release-candidate-artifacts.json")) as handle:
            self.assertEqual(json.load(handle), artifacts[:1])
        shutil.rmtree(os.path.join(work, "zuul-ansible"))
        status, output, _ = ansible(CANDIDATE, {"zuul": {}, "ansible_user_dir": home}, work, inventory="rehearsal,")
        self.assertEqual(status, 0, output)
        with open(os.path.join(home, "zuul-output", "logs", "release-candidate-artifacts.json")) as handle:
            self.assertEqual(json.load(handle), [], "no artifact: an empty list, which the script refuses")


class RehearseTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="rehearsal-run-")
        self.addCleanup(shutil.rmtree, self.work)
        self.home = os.path.join(self.work, "home")
        self.src = os.path.join(self.work, "src")
        script = os.path.join(self.src, "ci", "zuul", "rehearse.sh")
        os.makedirs(os.path.dirname(script))
        with open(script, "w") as handle:
            handle.write(SCRIPT)
        os.chmod(script, 0o755)
        self.seen_dir = os.path.join(self.work, "seen")
        os.makedirs(self.seen_dir)
        logs = os.path.join(self.home, "zuul-output", "logs")
        os.makedirs(logs)
        with open(os.path.join(logs, "release-candidate-artifacts.json"), "w") as handle:
            handle.write('[{"name": "aid-release-candidate"}]')
        self.rehearsal_work = os.path.join(self.home, "zuul-rehearsal")

    def run_job(self, exit_status=0, remove=True, timeout=7200, pre_timeout=900):
        for name, value in (("TEST_EXIT", str(exit_status)), ("TEST_REMOVE", "1" if remove else "0"), ("TEST_SEEN", self.seen_dir)):
            os.environ[name] = value
            self.addCleanup(os.environ.pop, name, None)
        return ansible(REHEARSE, {
            "zuul": {**ALLOWED, "project": {**ALLOWED["project"], "src_dir": self.src}, "timeout": timeout,
                     "pre_timeout": pre_timeout},
            "ansible_user_dir": self.home,
            "rehearsal_work": self.rehearsal_work, "aid_rehearsal_tailscale": {"authkey": AUTHKEY}}, self.work,
            inventory="rehearsal,")

    def seen(self):
        with open(os.path.join(self.seen_dir, "seen.json")) as handle:
            return json.load(handle)

    def assertKeyGone(self, output):
        self.assertNotIn(AUTHKEY, output, "the Tailscale key is in the output")
        self.assertFalse(os.path.exists(os.path.join(self.rehearsal_work, "authkey")), "the key was left on the node")

    def test_the_script_rehearses_from_the_checkout_with_the_key_for_it_alone(self):
        status, output, _ = self.run_job()
        self.assertEqual(status, 0, output)
        seen = self.seen()
        logs = os.path.join(self.home, "zuul-output", "logs")
        self.assertEqual(seen["argv"], [os.path.join(logs, "release-candidate-artifacts.json"), os.path.join(logs, "rehearsal")])
        self.assertEqual(seen["cwd"], self.src)
        self.assertEqual(seen["artifacts"], '[{"name": "aid-release-candidate"}]')
        self.assertEqual((seen["key"], seen["key_mode"]), (AUTHKEY, 0o600))
        self.assertEqual(stat.S_IMODE(os.stat(self.rehearsal_work).st_mode), 0o700)
        with open(os.path.join(logs, "rehearsal", "verdict.txt")) as handle:
            self.assertEqual(handle.read(), "verdict=pass\n", "the findings are with the build's logs")
        self.assertKeyGone(output)

    def test_the_script_has_the_jobs_time_left_after_its_pre_runs_whatever_the_ceiling(self):
        # Zuul counts the timeout from the job's start: what is left for the run is at least timeout less pre-timeout,
        # at today's two-hour ceiling and at three times it.
        for timeout, left in ((7200, "6300"), (21600, "20700")):
            with self.subTest(timeout=timeout):
                shutil.rmtree(os.path.join(self.work, "zuul-ansible"), ignore_errors=True)
                status, output, _ = self.run_job(timeout=timeout)
                self.assertEqual(status, 0, output)
                self.assertEqual(self.seen()["time_left"], left)

    def test_a_failing_verdict_fails_the_job_and_the_key_goes_all_the_same(self):
        status, output, _ = self.run_job(exit_status=1, remove=False)
        self.assertNotEqual(status, 0, output)
        self.assertKeyGone(output)

    def test_a_script_that_left_the_key_does_not_leave_it_on_the_node(self):
        status, output, _ = self.run_job(remove=False)
        self.assertEqual(status, 0, output)
        self.assertKeyGone(output)


def zuul_job_graph():
    """Zuul 14.3.0's own JobGraph class, from the installed zuul/model.py's source, without importing zuul.model: the
    tests install Zuul with --no-deps (README.md, "Tests"), and the model module's imports (opentelemetry, kazoo,
    jsonpath_rw, ...) are the scheduler's. The class needs none of them: its only free names are JobConfigurationError
    and ProjectMetadata (the latter in fromDict alone, which no test calls)."""
    import ast
    import importlib.util
    spec = importlib.util.find_spec("zuul")
    if spec is None:
        raise RuntimeError('no Zuul: install tests/zuul-requirements.txt (README.md, "Tests")')
    path = os.path.join(os.path.dirname(spec.origin), "model.py")
    with open(path) as handle:
        tree = ast.parse(handle.read(), path)
    graph = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "JobGraph")

    class JobConfigurationError(Exception):
        pass
    namespace = {"JobConfigurationError": JobConfigurationError, "ProjectMetadata": None}
    exec(compile(ast.Module(body=[graph], type_ignores=[]), path, "exec"), namespace)
    return namespace["JobGraph"]


# AIDepartment's non-voting gate jobs (its ci/zuul/zuul.d/jobs.yaml, `voting: false`): the quarantine runs.
NON_VOTING = ("aid-gate-quarantine-swift", "aid-gate-quarantine-node")


class JobTest(unittest.TestCase):
    """The job keeps the conditions of Kristóf's decision: final, gate's own guard first, its key nowhere else."""

    def load(self, name):
        with open(os.path.join(ROOT, "zuul.d", name)) as handle:
            return [item for item in yaml.load(handle, Loader=yaml.BaseLoader) or []]

    def test_the_job(self):
        items = self.load("rehearsal.yaml")
        job = next(item["job"] for item in items if "job" in item)
        nodeset = next(item["nodeset"] for item in items if "nodeset" in item)
        self.assertEqual(job["name"], "aid-gate-rehearsal")
        self.assertEqual(job["final"], "true")
        self.assertEqual(job["allowed-projects"], ["kristofk/AIDepartment"])
        self.assertEqual(job["pre-run"][0], "playbooks/rehearsal/guard.yaml", "the guard before anything else of the job's")
        self.assertEqual(job["secrets"], [{"name": "aid_rehearsal_tailscale", "secret": "aid-rehearsal-tailscale"}])
        # Its own inputs, hard: the plan names it, and it rehearses what aid-gate-aid-images kept. Then its VM's start
        # (AIDepartment#2695), soft so that the rehearsal runs while AIDepartment's gate doesn't list that job yet.
        self.assertEqual(job["dependencies"], ["aid-gate-plan", "aid-gate-aid-images",
                                               {"name": "aid-gate-start-rehearsal", "soft": "true"}])
        self.assertEqual(job["nodeset"], nodeset["name"])
        self.assertEqual(nodeset["nodes"], [{"name": "rehearsal", "label": "aid-rehearsal-node"}])
        self.assertNotIn("post-review", job, "gate is not post-review: the job's own guard holds it to gate")
        # The run's time is what the pre-runs leave of the job's: both set, the pre-runs' the smaller.
        self.assertLess(int(job["pre-timeout"]), int(job["timeout"]))

    def test_in_zuuls_job_graph_no_skip_or_non_voting_failure_skips_the_rehearsal(self):
        """The job's dependencies run through Zuul 14.3.0's own JobGraph, as QueueItem.setResult uses it: a failed build
        skips its dependents recursively, soft ones too; a job the plan leaves out (zuul.child_jobs) skips only hard
        ones (skip_soft=True). AIDepartment#2695's review: a non-voting job's failure must never skip the rehearsal."""
        import logging
        import types
        import uuid
        JobGraph = zuul_job_graph()
        job = next(item["job"] for item in self.load("rehearsal.yaml") if "job" in item)
        start = next(item["job"] for item in self.load("vm.yaml") if "job" in item and item["job"]["name"] == "aid-gate-start-rehearsal")

        def dependency(entry):
            if isinstance(entry, str):
                return types.SimpleNamespace(name=entry, soft=False)
            return types.SimpleNamespace(name=entry["name"], soft=entry.get("soft") == "true")
        ref = object()

        def stand_in(name, dependencies=()):
            return types.SimpleNamespace(name=name, uuid=uuid.uuid4().hex, all_refs=[ref], type="regular",
                                         dependencies=[dependency(entry) for entry in dependencies])
        names = lambda deps: [entry if isinstance(entry, str) else entry["name"] for entry in deps]
        parents = names(start["dependencies"])
        jobs = {name: stand_in(name) for name in parents + list(NON_VOTING)}
        jobs["aid-gate-start-rehearsal"] = stand_in("aid-gate-start-rehearsal", start["dependencies"])
        jobs["aid-gate-rehearsal"] = stand_in("aid-gate-rehearsal", job["dependencies"])
        graph = JobGraph({stand.uuid: stand for stand in jobs.values()})
        for stand in jobs.values():
            graph.addJob(stand)
        graph.freezeDependencies(logging.getLogger("test"))

        def skipped(name, skip_soft):
            return {dependent.name for dependent in graph.getDependentJobsRecursively(jobs[name], skip_soft=skip_soft)}
        for name in NON_VOTING:
            self.assertNotIn("aid-gate-rehearsal", skipped(name, False), f"{name} failed: the gate would pass without the rehearsal")
            self.assertNotIn("aid-gate-rehearsal", skipped(name, True))
        for name in parents[2:]:
            # Left out by the plan: the rehearsal still runs. Failed: it is skipped, but that job votes, so the gate fails.
            self.assertNotIn("aid-gate-rehearsal", skipped(name, True), f"the plan leaving out {name} skips the rehearsal")
            self.assertIn("aid-gate-rehearsal", skipped(name, False), name)
        for name in parents[:2]:
            self.assertIn("aid-gate-rehearsal", skipped(name, True), f"{name} is the rehearsal's own input")
        # Its VM's start failing skips the rehearsal (the gate fails: the start job votes); the plan leaving it out doesn't.
        self.assertIn("aid-gate-rehearsal", skipped("aid-gate-start-rehearsal", False))
        self.assertNotIn("aid-gate-rehearsal", skipped("aid-gate-start-rehearsal", True))

    def test_the_vm_start_jobs(self):
        """zuul.d/vm.yaml (AIDepartment#2695): node-less, final, AIDepartment's alone, one node each; the rehearsal's last
        in a release's gate, after every other voting job, the staging one beside staging's own dependencies."""
        jobs = {item["job"]["name"]: item["job"] for item in self.load("vm.yaml") if "job" in item}
        self.assertEqual(sorted(jobs), ["aid-gate-start-rehearsal", "aid-gate-start-staging"])
        for name, node in (("aid-gate-start-staging", "staging"), ("aid-gate-start-rehearsal", "rehearsal")):
            job = jobs[name]
            self.assertEqual(job["final"], "true")
            self.assertEqual(job["allowed-projects"], ["kristofk/AIDepartment"])
            self.assertEqual(job["nodeset"], {"nodes": []}, "on the executor: the forwarders admit it")
            self.assertEqual(job["run"], "playbooks/vm/start.yaml")
            self.assertEqual(job["vars"]["vm_node"], node)
            self.assertNotIn("secrets", job)
            self.assertEqual(job["dependencies"][0], "aid-gate-plan")
        staging = jobs["aid-gate-start-staging"]["dependencies"][1:]
        self.assertTrue(all(isinstance(d, dict) and d.get("soft") == "true" for d in staging), staging)
        rest = jobs["aid-gate-start-rehearsal"]["dependencies"]
        self.assertEqual(rest[:2], ["aid-gate-plan", "aid-gate-aid-images"])
        rest = rest[2:]
        self.assertTrue(rest, "the rehearsal's VM waits for the gate's other jobs")
        for dependency in rest:
            self.assertIsInstance(dependency, dict, dependency)
            self.assertEqual(dependency.get("soft"), "true", f"{dependency} must be soft: a skipped job holds nothing up")
        names = [dependency["name"] for dependency in rest]
        self.assertEqual(len(names), len(set(names)), "each job once")
        self.assertIn("aid-gate-staging", names, "one release VM at a time: staging's before the rehearsal's")
        self.assertIn("aid-bazel-everything", names, "the k3s node drained")
        for name in ("aid-gate-rehearsal", "aid-gate-start-rehearsal", "aid-gate-start-staging") + NON_VOTING:
            self.assertNotIn(name, names)
        self.assertTrue(all(name.startswith("aid-") for name in names), names)

    def test_no_other_job_names_the_rehearsal_key(self):
        for name in sorted(os.listdir(os.path.join(ROOT, "zuul.d"))):
            if name in ("rehearsal.yaml", "secrets.yaml"):
                continue
            with open(os.path.join(ROOT, "zuul.d", name)) as handle:
                self.assertNotIn("aid-rehearsal-tailscale", handle.read(), name)


if __name__ == "__main__":
    unittest.main()
