"""A release's candidate (AIDepartment#2556; its ci/zuul/publish.md, "Promotion"): playbooks/publish/release-candidate.py,
which binds the gate job's record to the tree Zuul prepared and finds it again by the merged commit's tree; the base
job's post-run playbooks/base/release-candidate.yaml, which returns it as the gate build's artifact; and the build stage
of aid-release (playbooks/publish/stage.yaml), which hands it to AIDepartment's script as CI_RELEASE_CANDIDATE_FILE.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(__file__))
import stub_github  # noqa: E402
from test_github_app_token import KEY  # noqa: E402
from test_playbooks import ROOT, ansible, setUpModule  # noqa: E402,F401
import test_publish  # noqa: E402

HELPER = os.path.join(ROOT, "playbooks", "publish", "release-candidate.py")
CANDIDATE = "aid-release-candidate"
spec = importlib.util.spec_from_file_location("release_candidate", HELPER)
candidate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(candidate)


def zuul_return(path, data):
    """What an untrusted playbook's zuul_return writes to the result file: Zuul 14.3.0's own set_value and merge."""
    test_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, test_dir)
    from test_playbooks import ZUUL_PLUGINS  # noqa: E402
    spec = importlib.util.spec_from_file_location("zuul_return_real", os.path.join(ZUUL_PLUGINS, "action", "zuul_return.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.set_value(path, data, None, None, None)


def artifacts_of(path):
    """The artifacts Zuul records for the build: its result file's data.zuul.artifacts, as the executor reads it."""
    with open(path) as handle:
        text = handle.read()
    return json.loads(text)["data"].get("zuul", {}).get("artifacts", []) if text else []


def git(cwd, *args):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def repository(path, text="0.30.0\n"):
    """A git checkout with one commit, as Zuul's merger prepares an item's; its tree."""
    os.makedirs(path, exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    for key, value in (("user.name", "test"), ("user.email", "test@example.com"), ("commit.gpgsign", "false")):
        git(path, "config", key, value)
    with open(os.path.join(path, "VERSION"), "w") as handle:
        handle.write(text)
    git(path, "add", "-A")
    git(path, "commit", "-qm", "prepared")
    return git(path, "rev-parse", "HEAD^{tree}")


def record(tree):
    return {"schema": 1, "version": "0.30.0", "tree": tree,
            "images": {"aid": "sha256:" + "1" * 64, "aid-broker": "sha256:" + "2" * 64, "aid-ingress": "sha256:" + "3" * 64},
            "keychain": {"digest": "sha256:" + "4" * 64, "size": 10}, "checks": ["PASS one"]}


class ZuulWeb(ThreadingHTTPServer):
    """zuul-web's builds API as far as find reads it: GET /api/tenant/aid/builds?... (Zuul's filters, newest first), and
    GET /api/tenant/aid/build/<uuid> for a build listed without its artifacts."""

    def __init__(self, builds):
        self.builds, self.calls, self.ignore_skip = builds, [], False
        web = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                web.calls.append(self.path)
                if self.path.startswith("/api/tenant/aid/builds?"):
                    query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                    skip, limit = int(query.get("skip", ["0"])[0]), int(query["limit"][0])
                    skip = 0 if web.ignore_skip else skip
                    body = [{k: v for k, v in b.items() if k != "_detail"} for b in web.builds[skip:skip + limit]]
                elif self.path.startswith("/api/tenant/aid/build/"):
                    uuid = self.path.rsplit("/", 1)[1]
                    body = next((b["_detail"] for b in web.builds if b["uuid"] == uuid), None)
                else:
                    body = None
                data = json.dumps(body).encode()
                self.send_response(200 if body is not None else 404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data)

        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"

    def __enter__(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.shutdown()
        self.server_close()


def build(uuid, end, artifacts, listed=True):
    b = {"uuid": uuid, "job_name": "aid-gate-aid-images", "result": "SUCCESS", "pipeline": "gate", "end_time": end}
    if listed:
        b["artifacts"] = artifacts
    else:
        b["_detail"] = {"uuid": uuid, "artifacts": artifacts}
    return b


def artifact(metadata):
    return {"name": "aid-release-candidate", "url": "https://zuul/logs/x/aid-release-candidate.json", "metadata": metadata}


class HelperTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="candidate-")
        self.addCleanup(shutil.rmtree, self.work)
        self.src = os.path.join(self.work, "src")
        self.tree = repository(self.src)

    def write(self, value):
        path = os.path.join(self.work, "aid-release-candidate.json")
        with open(path, "w") as handle:
            handle.write(value if isinstance(value, str) else json.dumps(value))
        return path

    def results(self):
        path = os.path.join(self.work, "results.json")
        open(path, "w").close()  # as the executor creates it
        return path

    def test_bind_adds_the_record_bound_to_the_prepared_tree(self):
        results = self.results()
        zuul_return(results, {"zuul": {"artifacts": [{"name": "report", "url": "report.html"}]}, "other": 1})
        added = candidate.bind(results, self.write(record(self.tree)), self.src, True)
        bound = {"name": CANDIDATE, "url": "aid-release-candidate.json", "metadata": record(self.tree)}
        self.assertEqual(added, [bound])
        self.assertEqual(artifacts_of(results), [{"name": "report", "url": "report.html"}, bound], "other artifacts stay")
        with open(results) as handle:
            self.assertEqual(json.load(handle)["data"]["other"], 1)

    def test_bind_adds_nothing_without_a_record_and_leaves_an_empty_file_empty(self):
        results = self.results()
        self.assertEqual(candidate.bind(results, os.path.join(self.work, "absent.json"), self.src, True), [])
        with open(results) as handle:
            self.assertEqual(handle.read(), "")

    def test_a_forged_artifact_of_the_reserved_name_is_removed_with_or_without_a_record(self):
        # An untrusted playbook returns an artifact of the reserved name, claiming another release's tree, through
        # Zuul's own zuul_return: with no record, without --bind, and with a record of this tree, it never survives.
        forged = {"name": CANDIDATE, "url": "x", "metadata": record("7" * 40)}
        for record_file, binding in ((os.path.join(self.work, "absent.json"), True), (self.write(record(self.tree)), False),
                                     (self.write(record(self.tree)), True)):
            results = self.results()
            zuul_return(results, {"zuul": {"artifacts": [forged]}})
            zuul_return(results, {"zuul": {"artifacts": [{"name": "report", "url": "r"}, forged]}})
            candidate.bind(results, record_file, self.src, binding)
            names = [(a["name"], a.get("metadata", {}).get("tree")) for a in artifacts_of(results)]
            self.assertEqual(names, [("report", None)] + ([(CANDIDATE, self.tree)] if binding and "absent" not in record_file else []),
                             (record_file, binding))

    def test_bind_refuses_a_record_of_another_tree_or_shape(self):
        with self.assertRaisesRegex(candidate.CandidateError, "claims tree 0{40}, and Zuul prepared tree"):
            candidate.bind(self.results(), self.write(record("0" * 40)), self.src, True)
        with self.assertRaisesRegex(candidate.CandidateError, "and only those"):
            candidate.bind(self.results(), self.write({**record(self.tree), "built_by": "https://elsewhere"}), self.src, True)
        with self.assertRaisesRegex(candidate.CandidateError, "does not read as JSON"):
            candidate.bind(self.results(), self.write("{"), self.src, True)

    def test_find_takes_the_newest_successful_build_of_this_tree(self):
        other = record("9" * 40)
        builds = [build("a" * 32, "2026-11-30T10:00:00", [artifact(other)]),
                  build("b" * 32, "2026-11-30T09:00:00", [artifact(record(self.tree))], listed=False),
                  build("c" * 32, "2026-11-30T08:00:00", [artifact({**record(self.tree), "version": "0.29.9"})])]
        out = os.path.join(self.work, "found.json")
        with ZuulWeb(builds) as web:
            found = candidate.find(web.url, "aid", self.src, out)
        self.assertEqual(found, {"found": True, "build": "b" * 32, "tree": self.tree})
        with open(out) as handle:
            self.assertEqual(json.load(handle), {**record(self.tree), "built_by": f"{web.url}/t/aid/build/{'b' * 32}"})
        query = web.calls[0]
        for part in ("project=kristofk%2FAIDepartment", "pipeline=gate", "job_name=aid-gate-aid-images", "result=SUCCESS"):
            self.assertIn(part, query)
        self.assertIn(f"/api/tenant/aid/build/{'b' * 32}", web.calls, "a build listed without artifacts is read whole")

    def test_find_reads_every_page_until_the_candidate(self):
        builds = [build(f"{i:032x}", f"2026-11-{30 - i // 100:02d}T{23 - (i % 100) // 5:02d}:00:00", [artifact(record("9" * 40))]) for i in range(150)]
        builds[120] = build("f" * 32, builds[120]["end_time"], [artifact(record(self.tree))])
        out = os.path.join(self.work, "found.json")
        with ZuulWeb(builds) as web:
            found = candidate.find(web.url, "aid", self.src, out, limit=100)
        self.assertEqual(found["build"], "f" * 32)
        self.assertTrue(any("/builds?" in call and "skip=100" in call for call in web.calls), web.calls)

    def test_find_has_no_ceiling_on_the_history_it_reads(self):
        # One build a page: the candidate is on page 251, past the former 200-page ceiling (review round 2).
        builds = [build(f"{i:032x}", "2026-11-30T10:00:00", [artifact(record("9" * 40))]) for i in range(260)]
        builds[250] = build("f" * 32, "2026-11-30T10:00:00", [artifact(record(self.tree))])
        out = os.path.join(self.work, "found.json")
        with ZuulWeb(builds) as web:
            self.assertEqual(candidate.find(web.url, "aid", self.src, out, limit=1)["build"], "f" * 32)
            self.assertEqual(len([c for c in web.calls if "/builds?" in c]), 251)
            # Absent: the list's end, found by a short page, is absence, however long the history.
            builds[250] = build("e" * 32, "2026-11-30T10:00:00", [artifact(record("9" * 40))])
            self.assertEqual(candidate.find(web.url, "aid", self.src, out, limit=7)["found"], False)

    def test_a_zuul_web_that_does_not_page_is_an_error_not_absence(self):
        builds = [build(f"{i:032x}", "2026-11-30T10:00:00", [artifact(record("9" * 40))]) for i in range(30)]
        with ZuulWeb(builds) as web:
            web.ignore_skip = True
            with self.assertRaisesRegex(candidate.CandidateError, "it is not paging"):
                candidate.find(web.url, "aid", self.src, os.path.join(self.work, "found.json"), limit=10)
            self.assertEqual(len(web.calls), 2, "it stops at the first repeated page")

    def test_a_push_that_leaves_version_alone_asks_zuul_web_nothing(self):
        base = git(self.src, "rev-parse", "HEAD")
        with open(os.path.join(self.src, "README"), "w") as handle:
            handle.write("a change that is no release\n")
        git(self.src, "add", "-A")
        git(self.src, "commit", "-qm", "docs")
        out = os.path.join(self.work, "found.json")
        with ZuulWeb([build("a" * 32, "2026-11-30T10:00:00", [artifact(record(self.tree))])]) as web:
            found = candidate.find(web.url, "aid", self.src, out, since=base)
            self.assertEqual((found["found"], found["skipped"]), (False, "VERSION unchanged: not a release"))
            self.assertEqual(web.calls, [])
            # VERSION raised since the old head: the lookup runs; an old head the checkout lacks counts as a change.
            tree = repository(self.src, "0.31.0\n")
            with ZuulWeb([build("b" * 32, "2026-11-30T10:00:00", [artifact(record(tree))])]) as raised:
                self.assertEqual(candidate.find(raised.url, "aid", self.src, out, since=base)["build"], "b" * 32)
                self.assertEqual(candidate.find(raised.url, "aid", self.src, out, since="0" * 40)["build"], "b" * 32)

    def test_find_writes_nothing_when_no_build_has_this_tree(self):
        out = os.path.join(self.work, "found.json")
        with ZuulWeb([build("a" * 32, "2026-11-30T10:00:00", [artifact(record("9" * 40))]),
                      {**build("b" * 32, "2026-11-30T11:00:00", [artifact(record(self.tree))]), "result": "FAILURE"}]) as web:
            self.assertEqual(candidate.find(web.url, "aid", self.src, out), {"found": False, "build": None, "tree": self.tree})
        self.assertFalse(os.path.exists(out))


class GatePostRunTest(unittest.TestCase):
    """playbooks/base/release-candidate.yaml under real Ansible with Zuul's plugins, against the result file an
    untrusted playbook's zuul_return (Zuul's own) wrote first: the artifacts Zuul would record for the build."""

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="candidate-play-")
        self.addCleanup(shutil.rmtree, self.work)
        shutil.copytree(os.path.join(ROOT, "playbooks"), os.path.join(self.work, "playbooks"))
        self.src = os.path.join(self.work, "work", "src", "github.com", "kristofk", "AIDepartment")
        self.tree = repository(self.src)
        self.logs = os.path.join(self.work, "logs")
        os.makedirs(self.logs)
        self.results = os.path.join(self.work, "work", "results.json")

    def run_play(self, job="aid-gate-aid-images", pipeline="gate", success=True, returned=None):
        # A second run in the same test sets Zuul's plugins up again; the result file starts as the executor makes it.
        shutil.rmtree(os.path.join(self.work, "zuul-ansible"), ignore_errors=True)
        open(self.results, "w").close()
        if returned:
            zuul_return(self.results, returned)
        status, output, _ = ansible(os.path.join(self.work, "playbooks", "base", "release-candidate.yaml"), {
            "zuul": {"job": job, "pipeline": pipeline, "tenant": "aid",
                     "project": {"canonical_name": "github.com/kristofk/AIDepartment", "src_dir": "src/github.com/kristofk/AIDepartment"},
                     "executor": {"log_root": self.logs, "work_root": os.path.join(self.work, "work"),
                                  "result_data_file": self.results}},
            "zuul_success": success}, self.work)
        return status, output, artifacts_of(self.results)

    def write(self, value):
        with open(os.path.join(self.logs, "aid-release-candidate.json"), "w") as handle:
            json.dump(value, handle)

    def test_a_record_of_the_prepared_tree_is_the_builds_artifact(self):
        self.write(record(self.tree))
        status, output, artifacts = self.run_play()
        self.assertEqual(status, 0, output)
        self.assertEqual(artifacts, [{"name": CANDIDATE, "url": "aid-release-candidate.json", "metadata": record(self.tree)}])

    def test_an_artifact_the_job_returned_itself_never_survives(self):
        # The job claims another release's tree by zuul_return, and writes no record (or one of its own tree).
        forged = {"zuul": {"artifacts": [{"name": CANDIDATE, "url": "x", "metadata": record("7" * 40)}]}}
        for kwargs in ({}, {"pipeline": "check"}, {"success": False}):
            status, output, artifacts = self.run_play(returned=forged, **kwargs)
            self.assertEqual((status, artifacts), (0, []), f"{kwargs}\n{output}")
        self.write(record(self.tree))
        status, output, artifacts = self.run_play(returned=forged)
        self.assertEqual(status, 0, output)
        self.assertEqual([a["metadata"]["tree"] for a in artifacts], [self.tree])

    def test_a_record_of_another_tree_fails_the_post_run(self):
        self.write(record("0" * 40))
        status, output, artifacts = self.run_play()
        self.assertNotEqual(status, 0, output)
        self.assertIn("and Zuul prepared tree", output)
        self.assertEqual(artifacts, [])

    def test_another_job_or_a_check_or_failed_build_binds_nothing(self):
        self.write(record(self.tree))
        for kwargs in ({"job": "aid-gate-image-clock"}, {"pipeline": "check"}, {"success": False}):
            status, output, artifacts = self.run_play(**kwargs)
            self.assertEqual((status, artifacts), (0, []), f"{kwargs}\n{output}")


class BuildStageCandidateTest(unittest.TestCase):
    """aid-release's build stage (stage.yaml with publish_candidate): the record reaches the script's state as
    CI_RELEASE_CANDIDATE_FILE, or nothing does. With test_publish's stage harness, not its tests."""

    run_stage = test_publish.StagePlaybookTest.run_stage
    seen = test_publish.StagePlaybookTest.seen

    def setUp(self):
        test_publish.StagePlaybookTest.setUp(self)
        self.tree = repository(self.src)
        self.stages = {"build": {"permissions": ["contents=read"], "candidate": True}}

    def build_stage(self, builds):
        with ZuulWeb(builds) as web, stub_github.StubGitHub(KEY.public_key(), granted={"contents": "read"}) as stub:
            self.web_root = web.url
            status, output, _ = self.run_stage(stub, "build")
        return status, output, web

    def test_the_candidate_of_this_tree_reaches_the_script(self):
        status, output, web = self.build_stage([build("d" * 32, "2026-11-30T10:00:00", [artifact(record(self.tree))])])
        self.assertEqual(status, 0, output)
        path = self.seen("build")["env"]["CI_RELEASE_CANDIDATE_FILE"]
        self.assertEqual(path, os.path.join(self.root, "release-candidate.json"))
        with open(path) as handle:
            self.assertEqual(json.load(handle), {**record(self.tree), "built_by": f"{web.url}/t/aid/build/{'d' * 32}"})
        self.assertEqual([n for n in os.listdir(os.path.join(self.work, "tmp")) if n.endswith("-candidate")], [],
                         "the executor's copy was left")

    def test_no_candidate_leaves_no_file_and_an_earlier_one_goes(self):
        with open(os.path.join(self.root, "release-candidate.json"), "w") as handle:
            handle.write("left by an earlier run")
        status, output, _ = self.build_stage([build("d" * 32, "2026-11-30T10:00:00", [artifact(record("9" * 40))])])
        self.assertEqual(status, 0, output)
        self.assertEqual(self.seen("build")["env"]["CI_RELEASE_CANDIDATE_FILE"], os.path.join(self.root, "release-candidate.json"))
        self.assertFalse(os.path.exists(os.path.join(self.root, "release-candidate.json")))

    def test_a_stage_without_candidate_gets_none(self):
        self.stages = {"build": {"permissions": ["contents=read"]}}
        status, output, web = self.build_stage([])
        self.assertEqual(status, 0, output)
        self.assertEqual(self.seen("build")["env"]["CI_RELEASE_CANDIDATE_FILE"], "")
        self.assertEqual(web.calls, [], "zuul-web was not asked")


if __name__ == "__main__":
    unittest.main()
