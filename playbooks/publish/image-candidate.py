#!/usr/bin/env python3
"""An image's candidate (AIDepartment#2593; its ci/zuul/publish.md, "Promotion"): the trusted half, on the executor.

AIDepartment's gate jobs that build an image post would publish (aid-gate-image-<app>, aid-gate-farm-worker,
aid-gate-zuul-node-image) keep the images they built and checked, and write their record to their logs,
aid-image-candidate.json: the job's claim, made by untrusted code. Its shape is {"schema", "tree", "images"}, images
naming each image's sha256 digest.

  image-candidate.py bind --results <file> --record <file> --src <dir> [--bind]
      The base job's last post-run, for those jobs: as release-candidate.py bind, with the artifact
      aid-image-candidate. Zuul's result file loses every artifact of that name the job returned itself; with --bind
      (gate, after a success), the record, if the job wrote one, is refused unless its tree is the tree Zuul's merger
      prepared for the item, and is added as the build's artifact.

  image-candidate.py find --zuul <web root> --tenant <tenant> --src <dir> --out <file> --jobs apps|infrastructure
      The build stage of aid-publish-apps (apps: aid-gate-image-<app> for each apps/<app>/ci/check-image.sh of <dir>)
      or aid-publish-images (infrastructure: aid-gate-farm-worker, aid-gate-zuul-node-image), before AIDepartment's
      script: for each job, the newest successful gate build whose artifact aid-image-candidate has the tree of the
      commit post runs on (<dir>). Each job's builds are read newest first, page by page, until that build, a page
      whose builds all ended more than retention_days (<dir>'s ci/image-promotion.json) before that commit's commit
      time (AIDepartment's gate removes candidates older than that), or the list's end. Writes
      {"candidates": [record + job + built_by, ...]} to <file>, and prints {"found": [jobs], "tree": ...}.

So a record reaches post only bound by Zuul to the tree it was built from, from the job that builds its images, and is
chosen only by the merged tree. Everything else AIDepartment's ci/image-candidate.mjs checks again, against content
digests and the job that builds each image.
"""

import argparse
import datetime
import importlib.util
import json
import os
import re
import subprocess
import sys
import urllib.parse

_spec = importlib.util.spec_from_file_location("release_candidate", os.path.join(os.path.dirname(os.path.abspath(__file__)), "release-candidate.py"))
release = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release)
CandidateError = release.CandidateError

ARTIFACT = "aid-image-candidate"
RECORD_FILE = "aid-image-candidate.json"
PROJECT = release.PROJECT
POLICY_FILE = "ci/image-promotion.json"
# The jobs whose candidates this binds and finds: AIDepartment's ci/zuul/gate.mjs names them (imageJob, FARM_WORKER_JOB,
# ZUUL_NODE_IMAGE_JOB). base's post-run (playbooks/base/image-candidate.yaml) matches the same pattern.
JOB = re.compile(r"^aid-gate-(image-[a-z][a-z0-9-]*|farm-worker|zuul-node-image)$")
INFRASTRUCTURE = ["aid-gate-farm-worker", "aid-gate-zuul-node-image"]
APP = re.compile(r"^[a-z][a-z0-9-]*$")
NAME = re.compile(r"^[a-z][a-z0-9-]*$")
DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
FIELDS = {"schema", "tree", "images"}


def record_of(value):
    if not isinstance(value, dict) or set(value) != FIELDS:
        raise CandidateError(f"the record has the fields {', '.join(sorted(FIELDS))}, and only those")
    if not isinstance(value.get("tree"), str) or not release.TREE.match(value["tree"]):
        raise CandidateError("the record's tree is not a git tree")
    images = value.get("images")
    if not isinstance(images, dict) or not images or not all(
            isinstance(name, str) and NAME.match(name) and isinstance(digest, str) and DIGEST.match(digest)
            for name, digest in images.items()):
        raise CandidateError("the record's images are not names with sha256 digests")
    return value


def bind(results_path, record_path, src, binding):
    return release.bind(results_path, record_path, src, binding, ARTIFACT, RECORD_FILE, record_of)


def jobs_of(kind, src):
    if kind == "infrastructure":
        return list(INFRASTRUCTURE)
    if kind != "apps":
        raise CandidateError(f"--jobs is apps or infrastructure, not {kind!r}")
    apps = os.path.join(src, "apps")
    return [f"aid-gate-image-{app}" for app in sorted(os.listdir(apps))
            if APP.match(app) and os.path.isfile(os.path.join(apps, app, "ci", "check-image.sh"))]


def retention_days(src):
    try:
        with open(os.path.join(src, POLICY_FILE)) as handle:
            days = json.load(handle).get("retention_days")
    except (OSError, ValueError, AttributeError) as error:
        raise CandidateError(f"{POLICY_FILE} gives no retention: {error}")
    if not isinstance(days, int) or isinstance(days, bool) or days < 1:
        raise CandidateError(f"{POLICY_FILE}'s retention_days is not a number of days")
    return days


def commit_time(src):
    try:
        seconds = subprocess.run(["git", "-C", src, "log", "-1", "--format=%ct", "HEAD"], check=True, capture_output=True,
                                 text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as error:
        raise CandidateError(f"the prepared checkout {src} has no commit time: {error}")
    if not seconds.isdigit():
        raise CandidateError(f"the prepared checkout {src} answered {seconds!r} for its commit time")
    return int(seconds)


def ended(build):
    """A build's end, in seconds since the epoch (zuul-web's end_time is UTC, without an offset); None if it has none."""
    value = build.get("end_time")
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return moment.timestamp()


def find_job(api, zuul, tenant, job, tree, cutoff, limit):
    seen = set()
    skip = 0
    while True:
        query = urllib.parse.urlencode({"project": PROJECT, "pipeline": "gate", "job_name": job, "result": "SUCCESS",
                                        "limit": str(limit), "skip": str(skip)})
        builds = release.get(f"{api}/builds?{query}")
        if not isinstance(builds, list):
            raise CandidateError("zuul-web's builds are not a list")
        valid = sorted((b for b in builds if isinstance(b, dict) and release.UUID.match(str(b.get("uuid", "")))),
                       key=lambda b: b.get("end_time") or "", reverse=True)
        for build in valid:
            if build.get("job_name") != job or build.get("result") != "SUCCESS" or build.get("pipeline", "gate") != "gate":
                continue
            artifacts = build.get("artifacts")
            if artifacts is None:
                artifacts = release.get(f"{api}/build/{build['uuid']}").get("artifacts") or []
            for artifact in artifacts:
                metadata = artifact.get("metadata") if isinstance(artifact, dict) else None
                if artifact.get("name") != ARTIFACT or not isinstance(metadata, dict) or metadata.get("tree") != tree:
                    continue
                return {**record_of(metadata), "job": job, "built_by": f"{zuul.rstrip('/')}/t/{tenant}/build/{build['uuid']}"}
        if len(builds) < limit:
            return None
        ends = [ended(b) for b in valid]
        if ends and all(end is not None and end < cutoff for end in ends):
            return None
        uuids = {b.get("uuid") for b in builds if isinstance(b, dict)}
        if uuids <= seen:
            raise CandidateError(f"zuul-web answered skip={skip} for {job} with builds it had answered already: it is"
                                 " not paging, so not deciding that there is no candidate")
        seen |= uuids
        skip += limit


def find(zuul, tenant, src, out, kind, limit=100):
    tree = release.tree_of(src)
    cutoff = commit_time(src) - retention_days(src) * 86400
    api = f"{zuul.rstrip('/')}/api/tenant/{urllib.parse.quote(tenant)}"
    candidates = []
    for job in jobs_of(kind, src):
        found = find_job(api, zuul, tenant, job, tree, cutoff, limit)
        if found:
            candidates.append(found)
    with open(out, "w") as handle:
        json.dump({"candidates": candidates}, handle)
    return {"found": [c["job"] for c in candidates], "tree": tree}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    b = commands.add_parser("bind")
    b.add_argument("--results", required=True)
    b.add_argument("--record", required=True)
    b.add_argument("--src", required=True)
    b.add_argument("--bind", action="store_true")
    f = commands.add_parser("find")
    f.add_argument("--zuul", required=True)
    f.add_argument("--tenant", required=True)
    f.add_argument("--src", required=True)
    f.add_argument("--out", required=True)
    f.add_argument("--jobs", required=True, choices=["apps", "infrastructure"])
    f.add_argument("--limit", type=int, default=100)
    args = parser.parse_args(argv)
    try:
        if args.command == "bind":
            print(json.dumps(bind(args.results, args.record, args.src, args.bind)))
        else:
            print(json.dumps(find(args.zuul, args.tenant, args.src, args.out, args.jobs, args.limit)))
    except (CandidateError, OSError, ValueError) as error:
        # OSError: zuul-web unreachable or answering an error status (urllib's errors); ValueError: not JSON.
        print(f"image-candidate: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
