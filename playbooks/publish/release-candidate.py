#!/usr/bin/env python3
"""A release's candidate (AIDepartment#2556; its ci/zuul/publish.md, "Promotion"): the trusted half, on the executor.

AIDepartment's gate job aid-gate-aid-images keeps the images it built and checked for a pull request that raises
VERSION, and writes their record to its logs, aid-release-candidate.json: the job's claim, made by untrusted code.

  release-candidate.py bind --results <file> --record <file> --src <dir> [--bind]
      The base job's last post-run, for that job: Zuul's result file (zuul.executor.result_data_file, where every
      zuul_return of the job's playbooks went, and which Zuul reads only after this) loses every artifact named
      aid-release-candidate, whoever returned it: only this step may name one. With --bind (gate, after a success), the
      record, if the job wrote one, is refused unless its tree is the tree of the state Zuul's merger prepared for the
      item (<dir>, on the executor, which no job content changes), and is added as the build's artifact. Prints what it
      added ([] for nothing).

  release-candidate.py find --zuul <web root> --tenant <tenant> --src <dir> --out <file> [--since <oldrev>]
      aid-release's build stage, before AIDepartment's script: the newest successful gate build of aid-gate-aid-images
      whose artifact aid-release-candidate has the tree of the commit post runs on (<dir>), its record written to
      <file> with the build's page as built_by; nothing written when there is none. Prints {"found": ..., "build": ...}.
      With --since, the push's old head: a push that leaves VERSION as it was releases nothing (AIDepartment's
      ci/aid-release.mjs plan), so zuul-web is not asked, and its outage fails no such merge.

So a record reaches post only bound by Zuul to the tree it was built from, and is chosen only by the merged tree: no
other change's job can claim it, since its own prepared tree differs. Everything else in the record is checked again by
AIDepartment's ci/release-candidate.mjs, against content digests.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request

ARTIFACT = "aid-release-candidate"
RECORD_FILE = "aid-release-candidate.json"
PROJECT = "kristofk/AIDepartment"
JOB = "aid-gate-aid-images"
TREE = re.compile(r"^[0-9a-f]{40}$")
UUID = re.compile(r"^[0-9a-f]{32}$")
# The fields AIDepartment's record has (validateRecord there checks them whole); built_by is this helper's to add.
FIELDS = {"schema", "version", "tree", "images", "keychain", "checks"}


class CandidateError(Exception):
    pass


def tree_of(src):
    try:
        tree = subprocess.run(["git", "-C", src, "rev-parse", "HEAD^{tree}"], check=True, capture_output=True,
                              text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as error:
        raise CandidateError(f"the prepared checkout {src} has no tree: {error}")
    if not TREE.match(tree):
        raise CandidateError(f"the prepared checkout {src} answered {tree!r} for its tree")
    return tree


def record_of(value):
    if not isinstance(value, dict) or set(value) != FIELDS:
        raise CandidateError(f"the record has the fields {', '.join(sorted(FIELDS))}, and only those")
    if not isinstance(value.get("tree"), str) or not TREE.match(value["tree"]):
        raise CandidateError("the record's tree is not a git tree")
    return value


def bound(record_path, src, artifact=ARTIFACT, record_file=RECORD_FILE, validate=record_of):
    """The artifact list for the job's record, bound to the prepared tree; [] when the job wrote no record. The keyword
    arguments name another kind of candidate (playbooks/publish/image-candidate.py)."""
    try:
        with open(record_path) as handle:
            text = handle.read()
    except FileNotFoundError:
        return []
    try:
        record = validate(json.loads(text))
    except json.JSONDecodeError as error:
        raise CandidateError(f"the record does not read as JSON: {error}")
    tree = tree_of(src)
    if record["tree"] != tree:
        raise CandidateError(f"the record claims tree {record['tree']}, and Zuul prepared tree {tree} for this item")
    return [{"name": artifact, "url": record_file, "metadata": record}]


def bind(results_path, record_path, src, binding, artifact=ARTIFACT, record_file=RECORD_FILE, validate=record_of):
    """Zuul's result file without any artifact of the reserved name, then with the bound one if `binding`. The file is
    Zuul's zuul_return format, {"data": ..., "secret_data": ...}; empty or absent is no data. One Zuul could not read
    (not JSON) is left as it is: Zuul then records no artifact of the build at all."""
    added = bound(record_path, src, artifact, record_file, validate) if binding else []
    try:
        with open(results_path) as handle:
            text = handle.read()
    except FileNotFoundError:
        text = ""
    try:
        results = json.loads(text) if text.strip() else {"data": {}, "secret_data": {}}
    except json.JSONDecodeError:
        if added:
            raise CandidateError("Zuul's result file does not read as JSON, so the candidate cannot be returned")
        return []
    if not isinstance(results, dict):
        raise CandidateError("Zuul's result file is not an object")
    data = results.setdefault("data", {})
    results.setdefault("secret_data", {})
    zuul = data.get("zuul") if isinstance(data.get("zuul"), dict) else None
    artifacts = zuul.get("artifacts") if zuul is not None else None
    kept = [a for a in artifacts if not (isinstance(a, dict) and a.get("name") == artifact)] if isinstance(artifacts, list) else []
    if added or isinstance(artifacts, list):
        if zuul is None:
            zuul = data["zuul"] = {}
        zuul["artifacts"] = kept + added
    if not text.strip() and not added:
        return []
    temporary = f"{results_path}.candidate"
    with open(temporary, "w") as handle:
        json.dump(results, handle)
    os.replace(temporary, results_path)
    return added


def get(url):
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def version_changed(src, since):
    """Whether the push from `since` to HEAD changed VERSION. Not knowing (an old head the checkout lacks) is a change:
    the lookup then runs, as it would without --since."""
    try:
        diff = subprocess.run(["git", "-C", src, "diff", "--quiet", since, "HEAD", "--", "VERSION"], capture_output=True)
    except OSError:
        return True
    return diff.returncode != 0


def find(zuul, tenant, src, out, limit=100, since=None):
    tree = tree_of(src)
    if since and not version_changed(src, since):
        return {"found": False, "build": None, "tree": tree, "skipped": "VERSION unchanged: not a release"}
    api = f"{zuul.rstrip('/')}/api/tenant/{urllib.parse.quote(tenant)}"
    # Every page, newest first as Zuul answers, until one is found or the list ends: a candidate behind any number of
    # newer gate builds is still a candidate, never taken for none, and there is no ceiling on the history read. Each
    # request is bounded (its page and get's timeout). A page shorter than asked for is the last. A full page that
    # brings no build not seen already means zuul-web is not paging (it ignored skip): an error, never absence, and
    # never an endless loop.
    seen = set()
    skip = 0
    while True:
        query = urllib.parse.urlencode({"project": PROJECT, "pipeline": "gate", "job_name": JOB, "result": "SUCCESS",
                                        "limit": str(limit), "skip": str(skip)})
        builds = get(f"{api}/builds?{query}")
        if not isinstance(builds, list):
            raise CandidateError("zuul-web's builds are not a list")
        found = match(api, zuul, tenant, tree, builds, out)
        if found:
            return found
        if len(builds) < limit:
            return {"found": False, "build": None, "tree": tree}
        uuids = {b.get("uuid") for b in builds if isinstance(b, dict)}
        if uuids <= seen:
            raise CandidateError(f"zuul-web answered skip={skip} with builds it had answered already: it is not paging,"
                                 " so not deciding that there is no candidate")
        seen |= uuids
        skip += limit


def match(api, zuul, tenant, tree, builds, out):
    # Within a page, by end time too, so that the newest match never rests on Zuul's order alone.
    builds = sorted((b for b in builds if isinstance(b, dict) and UUID.match(str(b.get("uuid", "")))),
                    key=lambda b: b.get("end_time") or "", reverse=True)
    for build in builds:
        if build.get("job_name") != JOB or build.get("result") != "SUCCESS" or build.get("pipeline", "gate") != "gate":
            continue
        artifacts = build.get("artifacts")
        if artifacts is None:
            artifacts = get(f"{api}/build/{build['uuid']}").get("artifacts") or []
        for artifact in artifacts:
            metadata = artifact.get("metadata") if isinstance(artifact, dict) else None
            if artifact.get("name") != ARTIFACT or not isinstance(metadata, dict) or metadata.get("tree") != tree:
                continue
            record = dict(record_of(metadata))
            record["built_by"] = f"{zuul.rstrip('/')}/t/{tenant}/build/{build['uuid']}"
            with open(out, "w") as handle:
                json.dump(record, handle)
            return {"found": True, "build": build["uuid"], "tree": tree}
    return None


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
    f.add_argument("--limit", type=int, default=100)
    f.add_argument("--since")
    args = parser.parse_args(argv)
    try:
        if args.command == "bind":
            print(json.dumps(bind(args.results, args.record, args.src, args.bind)))
        else:
            print(json.dumps(find(args.zuul, args.tenant, args.src, args.out, args.limit, args.since)))
    except CandidateError as error:
        print(f"release-candidate: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
