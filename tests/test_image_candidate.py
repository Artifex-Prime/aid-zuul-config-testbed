"""An image's candidate (AIDepartment#2593; its ci/zuul/publish.md, "Promotion"): playbooks/publish/image-candidate.py,
which binds an image job's record to the tree Zuul prepared and finds each image job's again by the merged commit's
tree; the base job's post-run playbooks/base/image-candidate.yaml, which returns it as the gate build's artifact; and
the build stages of aid-publish-apps and aid-publish-images (playbooks/publish/stage.yaml), which hand them to
AIDepartment's script as CI_IMAGE_CANDIDATES_FILE, and whose stage a failed lookup does not fail.
"""

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import stub_github  # noqa: E402
from test_github_app_token import KEY  # noqa: E402
from test_playbooks import ROOT, ansible, setUpModule  # noqa: E402,F401
import test_publish  # noqa: E402
from test_release_candidate import ZuulWeb, artifacts_of, git, zuul_return  # noqa: E402

HELPER = os.path.join(ROOT, "playbooks", "publish", "image-candidate.py")
CANDIDATE = "aid-image-candidate"
spec = importlib.util.spec_from_file_location("image_candidate", HELPER)
candidate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(candidate)

DAY = 86400


def checkout(path, apps=("clock", "template"), retention=7, when=None):
    """A git checkout as Zuul's merger prepares AIDepartment's: apps with an image check, one without, and the
    promotion policy; its last commit at `when` (seconds since the epoch). Answers its tree."""
    os.makedirs(path, exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    for key, value in (("user.name", "test"), ("user.email", "test@example.com"), ("commit.gpgsign", "false")):
        git(path, "config", key, value)
    for app in apps:
        os.makedirs(os.path.join(path, "apps", app, "ci"), exist_ok=True)
        with open(os.path.join(path, "apps", app, "ci", "check-image.sh"), "w") as handle:
            handle.write("#!/usr/bin/env bash\n")
    os.makedirs(os.path.join(path, "apps", "mock-aid"), exist_ok=True)
    with open(os.path.join(path, "apps", "mock-aid", "README.md"), "w") as handle:
        handle.write("no image\n")
    os.makedirs(os.path.join(path, "ci"), exist_ok=True)
    with open(os.path.join(path, "ci", "image-promotion.json"), "w") as handle:
        json.dump({"required": False, "retention_days": retention}, handle)
    git(path, "add", "-A")
    stamp = f"@{when} +0000" if when else "@1796126400 +0000"  # 2026-12-01T12:00:00Z
    env_date = {"GIT_COMMITTER_DATE": stamp, "GIT_AUTHOR_DATE": stamp}
    os.environ.update(env_date)
    try:
        git(path, "commit", "-qm", "prepared", "--allow-empty")
    finally:
        for key in env_date:
            os.environ.pop(key, None)
    return git(path, "rev-parse", "HEAD^{tree}")


def record(tree, images=None):
    return {"schema": 1, "tree": tree, "images": {"clock": "sha256:" + "1" * 64} if images is None else images}


def artifact(metadata):
    return {"name": CANDIDATE, "url": "https://zuul/logs/x/aid-image-candidate.json", "metadata": metadata}


def build(uuid, job, end, artifacts, listed=True):
    b = {"uuid": uuid, "job_name": job, "result": "SUCCESS", "pipeline": "gate", "end_time": end}
    if listed:
        b["artifacts"] = artifacts
    else:
        b["_detail"] = {"uuid": uuid, "artifacts": artifacts}
    return b


class JobWeb(ZuulWeb):
    """zuul-web's builds API with its job_name filter: each job's builds, newest first."""

    def __init__(self, builds):
        super().__init__(builds)
        handler = self.RequestHandlerClass
        web = self
        original = handler.do_GET

        def do_GET(request):
            import urllib.parse
            if request.path.startswith("/api/tenant/aid/builds?"):
                job = urllib.parse.parse_qs(urllib.parse.urlsplit(request.path).query)["job_name"][0]
                all_builds = web.builds
                web.builds = [b for b in all_builds if b["job_name"] == job]
                try:
                    return original(request)
                finally:
                    web.builds = all_builds
            return original(request)

        handler.do_GET = do_GET


class HelperTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="image-candidate-")
        self.addCleanup(shutil.rmtree, self.work)
        self.src = os.path.join(self.work, "src")
        self.tree = checkout(self.src)
        self.out = os.path.join(self.work, "found.json")

    def write(self, value):
        path = os.path.join(self.work, "aid-image-candidate.json")
        with open(path, "w") as handle:
            handle.write(value if isinstance(value, str) else json.dumps(value))
        return path

    def results(self):
        path = os.path.join(self.work, "results.json")
        open(path, "w").close()
        return path

    def found(self):
        with open(self.out) as handle:
            return json.load(handle)

    def test_bind_adds_the_record_and_removes_a_forged_one_of_either_kind_only_its_own(self):
        results = self.results()
        forged = {"name": CANDIDATE, "url": "x", "metadata": record("7" * 40)}
        release = {"name": "aid-release-candidate", "url": "y", "metadata": {}}
        zuul_return(results, {"zuul": {"artifacts": [{"name": "report", "url": "r"}, forged, release]}})
        added = candidate.bind(results, self.write(record(self.tree)), self.src, True)
        bound = {"name": CANDIDATE, "url": "aid-image-candidate.json", "metadata": record(self.tree)}
        self.assertEqual(added, [bound])
        # release-candidate.yaml removes the release's reserved name; this step only its own.
        self.assertEqual(artifacts_of(results), [{"name": "report", "url": "r"}, release, bound])
        results = self.results()
        zuul_return(results, {"zuul": {"artifacts": [forged]}})
        self.assertEqual(candidate.bind(results, self.write(record(self.tree)), self.src, False), [])
        self.assertEqual(artifacts_of(results), [])

    def test_bind_refuses_a_record_of_another_tree_or_shape(self):
        with self.assertRaisesRegex(candidate.CandidateError, "claims tree 0{40}, and Zuul prepared tree"):
            candidate.bind(self.results(), self.write(record("0" * 40)), self.src, True)
        for value, message in (({**record(self.tree), "job": "aid-gate-image-clock"}, "and only those"),
                               (record(self.tree, {"clock": "latest"}), "names with sha256 digests"),
                               (record(self.tree, {}), "names with sha256 digests")):
            with self.assertRaisesRegex(candidate.CandidateError, message):
                candidate.bind(self.results(), self.write(value), self.src, True)

    def test_the_apps_jobs_are_the_checkouts_apps_with_an_image_check(self):
        self.assertEqual(candidate.jobs_of("apps", self.src), ["aid-gate-image-clock", "aid-gate-image-template"])
        self.assertEqual(candidate.jobs_of("infrastructure", self.src), ["aid-gate-farm-worker", "aid-gate-zuul-node-image"])
        for job in candidate.jobs_of("apps", self.src) + candidate.jobs_of("infrastructure", self.src):
            self.assertRegex(job, candidate.JOB)

    def test_find_takes_each_jobs_newest_candidate_of_this_tree(self):
        other = record("9" * 40)
        node = record(self.tree, {"zuul-node": "sha256:" + "2" * 64, "zuul-post-node": "sha256:" + "3" * 64})
        builds = [build("a" * 32, "aid-gate-zuul-node-image", "2026-12-01T10:00:00", [artifact(other)]),
                  build("b" * 32, "aid-gate-zuul-node-image", "2026-12-01T09:00:00", [artifact(node)], listed=False),
                  build("c" * 32, "aid-gate-zuul-node-image", "2026-12-01T08:00:00", [artifact(record(self.tree))]),
                  build("d" * 32, "aid-gate-farm-worker", "2026-12-01T09:00:00", [artifact(other)])]
        with JobWeb(builds) as web:
            self.assertEqual(candidate.find(web.url, "aid", self.src, self.out, "infrastructure"),
                             {"found": ["aid-gate-zuul-node-image"], "tree": self.tree})
        self.assertEqual(self.found(), {"candidates": [
            {**node, "job": "aid-gate-zuul-node-image", "built_by": f"{web.url}/t/aid/build/{'b' * 32}"}]})
        self.assertIn(f"/api/tenant/aid/build/{'b' * 32}", web.calls, "a build listed without artifacts is read whole")
        for part in ("project=kristofk%2FAIDepartment", "pipeline=gate", "job_name=aid-gate-farm-worker", "result=SUCCESS"):
            self.assertTrue(any(part in call for call in web.calls), part)

    def test_find_stops_at_a_page_older_than_the_retention_and_writes_an_empty_list(self):
        # The commit is 2026-12-01T12:00Z and the retention 7 days: builds that ended before 2026-11-24T12:00Z hold
        # no candidate any more, so a page of them ends the job's search.
        builds = [build(f"{i:032x}", "aid-gate-image-clock", "2026-11-28T10:00:00", [artifact(record("9" * 40))]) for i in range(3)]
        builds += [build(f"{i + 3:032x}", "aid-gate-image-clock", "2026-11-20T10:00:00", [artifact(record("9" * 40))]) for i in range(6)]
        # A candidate of this tree past the retention is not looked for.
        builds.append(build("f" * 32, "aid-gate-image-clock", "2026-11-01T10:00:00", [artifact(record(self.tree))]))
        with JobWeb(builds) as web:
            self.assertEqual(candidate.find(web.url, "aid", self.src, self.out, "apps", limit=3)["found"], [])
        self.assertEqual(self.found(), {"candidates": []})
        clock = [call for call in web.calls if "job_name=aid-gate-image-clock" in call]
        self.assertEqual(len(clock), 2, "the second page, older than the retention, is the last read")
        self.assertEqual(len([call for call in web.calls if "job_name=aid-gate-image-template" in call]), 1)

    def test_find_needs_the_retention_and_a_paging_zuul_web(self):
        with open(os.path.join(self.src, "ci", "image-promotion.json"), "w") as handle:
            handle.write('{"required": false}')
        with self.assertRaisesRegex(candidate.CandidateError, "retention_days is not a number"):
            candidate.find("http://127.0.0.1:9", "aid", self.src, self.out, "apps")
        self.assertFalse(os.path.exists(self.out))
        checkout(self.src)
        builds = [build(f"{i:032x}", "aid-gate-farm-worker", "2026-11-30T10:00:00", [artifact(record("9" * 40))]) for i in range(30)]
        with JobWeb(builds) as web:
            web.ignore_skip = True
            with self.assertRaisesRegex(candidate.CandidateError, "it is not paging"):
                candidate.find(web.url, "aid", self.src, self.out, "infrastructure", limit=10)

    def test_the_command_line_reports_an_unreachable_zuul_web_as_a_failure(self):
        status = candidate.main(["find", "--zuul", "http://127.0.0.1:9", "--tenant", "aid", "--src", self.src,
                                 "--out", self.out, "--jobs", "apps"])
        self.assertEqual(status, 1)
        self.assertFalse(os.path.exists(self.out))


class GatePostRunTest(unittest.TestCase):
    """playbooks/base/image-candidate.yaml under real Ansible with Zuul's plugins."""

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="image-candidate-play-")
        self.addCleanup(shutil.rmtree, self.work)
        shutil.copytree(os.path.join(ROOT, "playbooks"), os.path.join(self.work, "playbooks"))
        self.src = os.path.join(self.work, "work", "src", "github.com", "kristofk", "AIDepartment")
        self.tree = checkout(self.src)
        self.logs = os.path.join(self.work, "logs")
        os.makedirs(self.logs)
        self.results = os.path.join(self.work, "work", "results.json")

    def run_play(self, job="aid-gate-image-clock", pipeline="gate", success=True, returned=None):
        shutil.rmtree(os.path.join(self.work, "zuul-ansible"), ignore_errors=True)
        open(self.results, "w").close()
        if returned:
            zuul_return(self.results, returned)
        status, output, _ = ansible(os.path.join(self.work, "playbooks", "base", "image-candidate.yaml"), {
            "zuul": {"job": job, "pipeline": pipeline, "tenant": "aid",
                     "project": {"canonical_name": "github.com/kristofk/AIDepartment", "src_dir": "src/github.com/kristofk/AIDepartment"},
                     "executor": {"log_root": self.logs, "work_root": os.path.join(self.work, "work"),
                                  "result_data_file": self.results}},
            "zuul_success": success}, self.work)
        return status, output, artifacts_of(self.results)

    def write(self, value):
        with open(os.path.join(self.logs, "aid-image-candidate.json"), "w") as handle:
            json.dump(value, handle)

    def test_each_image_job_binds_its_record_and_a_forged_one_never_survives(self):
        forged = {"zuul": {"artifacts": [{"name": CANDIDATE, "url": "x", "metadata": record("7" * 40)}]}}
        self.write(record(self.tree))
        for job in ("aid-gate-image-clock", "aid-gate-farm-worker", "aid-gate-zuul-node-image"):
            status, output, artifacts = self.run_play(job=job, returned=forged)
            self.assertEqual(status, 0, output)
            self.assertEqual(artifacts, [{"name": CANDIDATE, "url": "aid-image-candidate.json", "metadata": record(self.tree)}], job)
        for kwargs in ({"pipeline": "check"}, {"success": False}):
            status, output, artifacts = self.run_play(returned=forged, **kwargs)
            self.assertEqual((status, artifacts), (0, []), f"{kwargs}\n{output}")

    def test_another_job_binds_nothing_and_another_tree_fails(self):
        self.write(record(self.tree))
        for job in ("aid-gate-aid-images", "aid-bazel-everything", "aid-gate-image-", "aid-gate-image-Clock"):
            status, output, artifacts = self.run_play(job=job)
            self.assertEqual((status, artifacts), (0, []), f"{job}\n{output}")
        self.write(record("0" * 40))
        status, output, artifacts = self.run_play()
        self.assertNotEqual(status, 0, output)
        self.assertIn("and Zuul prepared tree", output)


class BuildStageImageCandidatesTest(unittest.TestCase):
    """The build stages of aid-publish-apps and aid-publish-images (stage.yaml with publish_image_candidates)."""

    run_stage = test_publish.StagePlaybookTest.run_stage
    seen = test_publish.StagePlaybookTest.seen

    def setUp(self):
        test_publish.StagePlaybookTest.setUp(self)
        self.tree = checkout(self.src)
        self.stages = {"build": {"permissions": ["contents=read"], "image_candidates": "apps"}}
        self.file = os.path.join(self.root, "image-candidates.json")

    def build_stage(self, builds):
        with JobWeb(builds) as web, stub_github.StubGitHub(KEY.public_key(), granted={"contents": "read"}) as stub:
            self.web_root = web.url
            status, output, _ = self.run_stage(stub, "build")
        return status, output, web

    def test_the_candidates_of_this_tree_reach_the_script(self):
        status, output, web = self.build_stage([build("d" * 32, "aid-gate-image-template", "2026-12-01T10:00:00", [artifact(record(self.tree, {"template": "sha256:" + "4" * 64}))])])
        self.assertEqual(status, 0, output)
        self.assertEqual(self.seen("build")["env"]["CI_IMAGE_CANDIDATES_FILE"], self.file)
        with open(self.file) as handle:
            self.assertEqual(json.load(handle), {"candidates": [{**record(self.tree, {"template": "sha256:" + "4" * 64}),
                                                                 "job": "aid-gate-image-template", "built_by": f"{web.url}/t/aid/build/{'d' * 32}"}]})
        self.assertEqual([n for n in os.listdir(os.path.join(self.work, "tmp")) if n.endswith("-image-candidates")], [],
                         "the executor's copy was left")

    def test_a_failed_lookup_fails_no_stage_and_leaves_no_file(self):
        with open(self.file, "w") as handle:
            handle.write("left by an earlier run")
        with stub_github.StubGitHub(KEY.public_key(), granted={"contents": "read"}) as stub:
            self.web_root = "http://127.0.0.1:9"
            status, output, _ = self.run_stage(stub, "build")
        self.assertEqual(status, 0, output)
        self.assertIn("image-candidate:", output, "the lookup's failure is in the log")
        self.assertEqual(self.seen("build")["env"]["CI_IMAGE_CANDIDATES_FILE"], self.file)
        self.assertFalse(os.path.exists(self.file))

    def test_a_stage_without_image_candidates_gets_none(self):
        self.stages = {"build": {"permissions": ["contents=read"]}}
        status, output, web = self.build_stage([])
        self.assertEqual(status, 0, output)
        self.assertEqual(self.seen("build")["env"]["CI_IMAGE_CANDIDATES_FILE"], "")
        self.assertEqual(web.calls, [], "zuul-web was not asked")


if __name__ == "__main__":
    unittest.main()
