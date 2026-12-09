"""The release's playbooks under real Ansible, as Zuul 14.3.0 runs them (ansible-core 2.18, requirements.txt):
playbooks/release/credentials.yaml with the real helper against a stand-in for GitHub (stub_github.py), and
playbooks/secrets/guard.yaml. Their command tasks run Zuul's own command plugin, as its executor installs it
(zuul-requirements.txt; AIDepartment#1542): it keeps none of a no_log task's output, which plain Ansible keeps. Zuul's
zuul_return is a stand-in (plugins/action/zuul_return.py) that records what a playbook returns.

credentials.yaml is copied unchanged into a directory of the test's own. Beside it is a shim of the helper's name
that runs the real helper with --api pointed at the stand-in, so the trusted playbook needs no setting for it.
"""

import glob
import importlib.util
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import stub_github  # noqa: E402
from test_github_app_token import KEY, PEM, github_fingerprint  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PLAYBOOK = os.path.join(ROOT, "playbooks", "release", "credentials.yaml")
HELPER = os.path.join(ROOT, "playbooks", "release", "github-app-token.py")
GUARD = os.path.join(ROOT, "playbooks", "secrets", "guard.yaml")
ANSIBLE = shutil.which("ansible-playbook", path=os.path.dirname(sys.executable)) or shutil.which("ansible-playbook")


# Zuul 14.3.0's plugins for Ansible 11, its default, as installed by zuul-requirements.txt.
ZUUL = importlib.util.find_spec("zuul")
ZUUL_PLUGINS = ZUUL and os.path.join(os.path.dirname(ZUUL.origin), "ansible", "11")


def zuul_plugins(work):
    """Zuul's Ansible plugins, set up as its executor sets them up (zuul/lib/ansible.py, copyAnsibleFiles): its
    zuul/ansible/11/ copied to <dir>/zuul/ansible/, with <dir> on PYTHONPATH, so that the plugins import zuul.ansible.
    Its zuul_return is replaced by the stand-in. Returns the environment that makes Ansible use them as the executor's
    ansible.cfg does (writeAnsibleConfig, runAnsible), the build's log going to <work>/job-output.txt.

    Zuul's callbacks matter: with them loaded, as on the executor, ansible.builtin.command runs Zuul's command action,
    which a no_log task's output does not get past. Without them it runs Ansible's own, and Zuul's module then fails
    for want of a zuul_log_id."""
    root = os.path.join(work, "zuul-ansible")
    plugins = os.path.join(root, "zuul", "ansible")
    shutil.copytree(ZUUL_PLUGINS, plugins, ignore=shutil.ignore_patterns("__pycache__"))
    for package in (os.path.join(root, "zuul"), plugins):
        open(os.path.join(package, "__init__.py"), "a").close()
    shutil.copyfile(os.path.join(HERE, "plugins", "action", "zuul_return.py"),
                    os.path.join(plugins, "action", "zuul_return.py"))
    sys.path.insert(0, root)
    try:
        from zuul.ansible import logconfig
    finally:
        sys.path.remove(root)
        for name in [n for n in sys.modules if n == "zuul" or n.startswith("zuul.")]:
            del sys.modules[name]
    logging_json = os.path.join(work, "logging.json")
    logconfig.JobLoggingConfig(test_log_output_text_file=os.path.join(work, "job-output.txt")).writeJson(logging_json)
    return {"PYTHONPATH": root, "ANSIBLE_ACTION_PLUGINS": os.path.join(plugins, "action"),
            "ANSIBLE_LIBRARY": os.path.join(plugins, "library"),
            "ANSIBLE_MODULE_UTILS": os.path.join(plugins, "library", "module_utils"),
            "ANSIBLE_CALLBACK_PLUGINS": os.path.join(plugins, "callback"), "ANSIBLE_STDOUT_CALLBACK": "zuul_stream",
            "ANSIBLE_FILTER_PLUGINS": os.path.join(plugins, "filter"),
            # A playbook with a secret: Zuul prints no task's arguments.
            "ANSIBLE_DISPLAY_ARGS_TO_STDOUT": "False",
            "ZUUL_JOB_LOG_CONFIG": logging_json, "ZUUL_JOBDIR": work, "ZUUL_JOB_FAILURE_OUTPUT": "[]",
            # Zuul's defaults: 1 GiB of output at most, and stdout and stderr apart only when a job asks.
            "ZUUL_OUTPUT_MAX_BYTES": str(1024 * 1024 * 1024), "ZUUL_ANSIBLE_SPLIT_STREAMS": "False"}


def ansible(playbook, extra_vars, work, inventory="localhost,", env=None):
    """Runs the playbook on localhost with Zuul's plugins; returns its exit status, its output, and what it returned to
    Zuul. Its output is Ansible's, the build's log (job-output.txt, with zuul_json's job-output.json in it), and the
    console log Zuul's command module wrote for each command task (/tmp/console-*.log, which Zuul streams)."""
    vars_file = os.path.join(work, "vars.json")
    with open(vars_file, "w") as handle:
        json.dump(extra_vars, handle)
    returned = os.path.join(work, "returned.json")
    tmp = os.path.join(work, "tmp")
    os.makedirs(tmp, exist_ok=True)
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("ZUUL_")}, **zuul_plugins(work),
           "TEST_ZUUL_RETURN": returned, "ANSIBLE_NOCOLOR": "1", "ANSIBLE_LOCALHOST_WARNING": "False",
           "ANSIBLE_INVENTORY_UNPARSED_WARNING": "False", "ANSIBLE_RETRY_FILES_ENABLED": "False",
           # The job's own temporary directory, as Zuul sets it (local_tmp, TMP).
           "ANSIBLE_LOCAL_TEMP": tmp, "TMP": tmp, **(env or {})}
    consoles = set(glob.glob("/tmp/console-*.log"))
    result = subprocess.run([ANSIBLE, "-i", inventory, "-c", "local", playbook, "-e", f"@{vars_file}",
                             "-e", f"ansible_python_interpreter={sys.executable}",
                             # As verbose as Ansible goes: what no_log must keep out shows here first.
                             "-vvv"],
                            capture_output=True, text=True, env=env, timeout=300)
    logs = ""
    for path in [os.path.join(work, "job-output.txt")] + sorted(set(glob.glob("/tmp/console-*.log")) - consoles):
        if os.path.exists(path):
            with open(path) as handle:
                logs += handle.read()
            if path.startswith("/tmp/console-"):
                os.unlink(path)
    data = []
    if os.path.exists(returned):
        with open(returned) as handle:
            data = json.load(handle)
    return result.returncode, result.stdout + result.stderr + logs, data


TOKEN_TASK = "A token of the release's App, made, checked and revoked"


def build_log(output):
    """The build's log (job-output.txt) in the output, by task: {task name: its lines}, in order."""
    tasks = {}
    lines = None
    for line in output.splitlines():
        # "<date> <time> | <text>", as Zuul's zuul_stream writes it.
        if line[:4].isdigit() and " | " in line:
            text = line.split(" | ", 1)[1]
            if text.startswith("TASK ["):
                lines = tasks.setdefault(text[len("TASK ["):].rstrip("]"), [])
            elif lines is not None:
                lines.append(text)
    return tasks


def failed_task(output):
    """The first task the build's log shows failing."""
    for task, lines in build_log(output).items():
        if any(line.startswith(("localhost | ERROR", "localhost | FAILED")) for line in lines):
            return task
    return None


def setUpModule():
    if not ANSIBLE:
        raise RuntimeError("no ansible-playbook: install tests/requirements.txt (README.md, \"Tests\")")
    if not ZUUL_PLUGINS or not os.path.isdir(ZUUL_PLUGINS):
        raise RuntimeError("no Zuul: install tests/zuul-requirements.txt (README.md, \"Tests\")")


class CredentialsPlaybookTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="credentials-")
        self.addCleanup(shutil.rmtree, self.work)
        self.playbook = os.path.join(self.work, "credentials.yaml")
        shutil.copyfile(PLAYBOOK, self.playbook)

    def run_with(self, stub):
        with open(os.path.join(self.work, "github-app-token.py"), "w") as shim:
            # The shim also records how the key file it is given is kept: key-file.json.
            shim.write("import json, os, runpy, stat, sys\n"
                       "key = sys.argv[sys.argv.index('--key-file') + 1]\n"
                       f"with open({os.path.join(self.work, 'key-file.json')!r}, 'w') as handle:\n"
                       "    json.dump({'path': key, 'mode': stat.S_IMODE(os.stat(key).st_mode),\n"
                       "               'directory_mode': stat.S_IMODE(os.stat(os.path.dirname(key)).st_mode)}, handle)\n"
                       f"sys.argv[1:] += ['--api', {stub.url!r}]\n"
                       f"sys.argv[0] = {HELPER!r}\n"
                       f"runpy.run_path({HELPER!r}, run_name='__main__')\n")
        return ansible(self.playbook, {"aid_release_github": {"app_id": stub_github.APP_ID,
                                                              "private_key": PEM.decode()}}, self.work)

    def assertNoSecret(self, stub, output):
        self.assertNotIn(b"".join(PEM.splitlines()[1:-1]).decode()[:40], output, "the App's key is in the output")
        for secret in stub.secrets():
            self.assertNotIn(secret, output, "a JWT or the token is in the output")

    def assertKeyRemoved(self):
        """The key reached the helper as a file only the job reads, in a directory of its own in the job's TMP, and
        the directory is gone."""
        with open(os.path.join(self.work, "key-file.json")) as handle:
            key = json.load(handle)
        self.assertEqual(os.path.dirname(os.path.dirname(key["path"])), os.path.join(self.work, "tmp"), key)
        self.assertEqual((key["mode"], key["directory_mode"]), (0o600, 0o700), key)
        self.assertFalse(os.path.exists(os.path.dirname(key["path"])), "the App's key was left behind")
        self.assertEqual(glob.glob(os.path.join(self.work, "tmp", "*-release-key")), [])

    def test_success_returns_what_github_granted_as_the_artifact(self):
        with stub_github.StubGitHub(KEY.public_key()) as stub:
            status, output, returned = self.run_with(stub)
        self.assertEqual(status, 0, output)
        self.assertEqual(len(returned), 1, returned)
        artifacts = returned[0]["zuul"]["artifacts"]
        self.assertEqual([(a["name"], a["url"]) for a in artifacts],
                         [("release-credential", "https://github.com/apps/aid-release")])
        metadata = artifacts[0]["metadata"]
        self.assertEqual(metadata["permissions"], {"contents": "write"})
        self.assertEqual(metadata["repository"], stub_github.REPOSITORY)
        self.assertEqual(metadata["key_fingerprint"], github_fingerprint(KEY))
        self.assertIs(metadata["revoked"], True)
        self.assertTrue(stub.revoked())
        self.assertIn("What GitHub granted", output)
        # The helper's own task in the build's log: its JSON, not Zuul's "Output suppressed".
        token_task = "\n".join(build_log(output)[TOKEN_TASK])
        self.assertIn(github_fingerprint(KEY), token_task, output)
        self.assertNotIn("Output suppressed", token_task)
        self.assertNoSecret(stub, output)
        self.assertKeyRemoved()

    def test_a_refused_grant_fails_the_playbook_and_returns_the_error(self):
        with stub_github.StubGitHub(KEY.public_key(), granted={"contents": "read"}) as stub:
            status, output, returned = self.run_with(stub)
        self.assertNotEqual(status, 0, output)
        # It fails at the helper's task, whose output in the log names what GitHub granted.
        self.assertEqual(failed_task(output), TOKEN_TASK, output)
        self.assertIn("GitHub granted {'contents': 'read'}", output)
        artifact = returned[0]["zuul"]["artifacts"][0]
        self.assertEqual((artifact["name"], artifact["url"]), ("release-credential", "https://github.com/apps/aid-release"))
        self.assertIn("GitHub granted {'contents': 'read'}", artifact["metadata"]["error"])
        self.assertTrue(stub.revoked())
        self.assertNoSecret(stub, output)
        self.assertKeyRemoved()

    def test_a_failed_revocation_fails_the_playbook(self):
        with stub_github.StubGitHub(KEY.public_key(), fail={"revoke": 500}) as stub:
            status, output, returned = self.run_with(stub)
        self.assertNotEqual(status, 0, output)
        self.assertEqual(failed_task(output), TOKEN_TASK, output)
        self.assertIn("DELETE /installation/token: 500", returned[0]["zuul"]["artifacts"][0]["metadata"]["error"])
        self.assertNoSecret(stub, output)
        self.assertKeyRemoved()

    def test_a_key_github_does_not_know_fails_at_the_helper_with_its_answer(self):
        # What the first runs on main would have said (AIDepartment#1542): GitHub's 401, in the log.
        with stub_github.StubGitHub(KEY.public_key(), fail={"installation": 401}) as stub:
            status, output, returned = self.run_with(stub)
        self.assertNotEqual(status, 0, output)
        self.assertEqual(failed_task(output), TOKEN_TASK, output)
        self.assertIn("/installation: 401", output)
        self.assertIn("/installation: 401", returned[0]["zuul"]["artifacts"][0]["metadata"]["error"])
        self.assertNoSecret(stub, output)
        self.assertKeyRemoved()


class ZuulCommandTest(unittest.TestCase):
    """The tests run Zuul's command module, as the executor does: a no_log task registers no output (AIDepartment#1542),
    which plain Ansible would keep. If this fails, the playbook tests no longer show what Zuul would do."""

    def test_a_no_log_command_task_registers_no_output_and_another_does(self):
        work = tempfile.mkdtemp(prefix="zuul-command-")
        self.addCleanup(shutil.rmtree, work)
        playbook = os.path.join(work, "command.yaml")
        with open(playbook, "w") as handle:
            handle.write("- hosts: localhost\n"
                         "  gather_facts: false\n"
                         "  tasks:\n"
                         "    - ansible.builtin.command: {argv: [echo, hidden]}\n"
                         "      register: hidden\n"
                         "      no_log: true\n"
                         "    - ansible.builtin.command: {argv: [echo, shown]}\n"
                         "      register: shown\n"
                         "    - ansible.builtin.assert:\n"
                         "        that: [hidden.rc == 0, hidden.stdout == '', shown.stdout == 'shown']\n")
        status, output, _ = ansible(playbook, {}, work)
        self.assertEqual(status, 0, output)
        self.assertIn("Output suppressed because no_log was given", output)


class GuardPlaybookTest(unittest.TestCase):
    ALLOWED = {"job": "aid-release-credentials", "pipeline": "post", "ref": "refs/heads/main",
               "project": {"canonical_name": "github.com/kristofk/AIDepartment"}}

    def guard(self, **zuul):
        work = tempfile.mkdtemp(prefix="guard-")
        self.addCleanup(shutil.rmtree, work)
        variables = {"zuul": {**self.ALLOWED, **zuul}, "secret_pipelines": ["post"],
                     "secret_projects": ["github.com/kristofk/AIDepartment"]}
        return ansible(GUARD, variables, work)

    def assertRefused(self, **zuul):
        status, output, returned = self.guard(**zuul)
        self.assertNotEqual(status, 0, output)
        self.assertIn("has a secret, and runs only on a merged ref", " ".join(output.split()))
        self.assertEqual(returned, [{"zuul": {"retry": False}}], "the refusal must not be retried")

    def test_a_merged_ref_in_its_pipeline_for_its_project_may_have_it(self):
        status, output, returned = self.guard()
        self.assertEqual(status, 0, output)
        self.assertIn("may have its secret here: refs/heads/main in post", output)
        self.assertEqual(returned, [])

    def test_a_proposed_change_is_refused(self):
        self.assertRefused(change="1489", pipeline="post")

    def test_another_pipeline_is_refused(self):
        self.assertRefused(pipeline="gate")

    def test_another_project_is_refused(self):
        self.assertRefused(project={"canonical_name": "github.com/kristofk/other"})


STAGING_RESET = os.path.join(ROOT, "playbooks", "base", "staging-reset.yaml")
REHEARSAL_RESET = os.path.join(ROOT, "playbooks", "base", "rehearsal-reset.yaml")
STAGING_CLEANUP = os.path.join(ROOT, "playbooks", "base", "cleanup.yaml")
HOST_KEY_TASKS = os.path.join(ROOT, "playbooks", "base", "node-host-key.yaml")
HOST_KEYS = os.path.join(ROOT, "playbooks", "base", "node-host-keys.yaml")
STAGING_NODE = "staging-node.zuul-staging.svc.cluster.local"
REHEARSAL_NODE = "rehearsal-node.zuul-staging.svc.cluster.local"
# Each VM's reset and stop, by the path the stand-in records it under.
VM_PATHS = {STAGING_NODE: "/staging", REHEARSAL_NODE: "/rehearsal"}
# In the test, each VM node is an address of this machine's own (Linux routes all of 127/8 to lo), where a stand-in
# SSH server answers with a host key made for the run.
TEST_ADDRESSES = {STAGING_NODE: "127.0.0.2", REHEARSAL_NODE: "127.0.0.3"}
OTHER_NODE = "node-0.node.zuul-nodes.svc.cluster.local"


def host_key(work, name):
    """A new ed25519 host key: (its file, its public line `ssh-ed25519 <base64>`)."""
    path = os.path.join(work, name)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", path], check=True)
    with open(path + ".pub") as handle:
        return path, " ".join(handle.read().split()[:2])


class SshNode:
    """A stand-in for a VM node's sshd (paramiko, Zuul's own SSH library): its host key, any user without a credential,
    and each command run here, its output and exit status passed back, as a guest's shell would."""

    def __init__(self, address, key_file):
        import socket
        import threading
        import paramiko
        self.key = paramiko.Ed25519Key(filename=key_file)
        # The wait's probe reads the banner and hangs up: paramiko logs that as an error, which it is not here.
        logger = logging.getLogger("paramiko.transport")
        level, logger.level = logger.level, logging.CRITICAL
        self.restore = lambda: logger.setLevel(level)
        self.commands = []
        self.listener = socket.socket()
        self.listener.bind((address, 0))
        self.listener.listen(20)
        self.listener.settimeout(0.1)
        self.port = self.listener.getsockname()[1]
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        import socket
        import threading
        import paramiko
        node = self

        class Interface(paramiko.ServerInterface):
            def get_allowed_auths(self, username):
                return "none"

            def check_auth_none(self, username):
                return paramiko.AUTH_SUCCESSFUL

            def check_channel_request(self, kind, chanid):
                return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

            def check_channel_pty_request(self, *args):
                return True

            def check_channel_env_request(self, *args):
                return True

            def check_channel_exec_request(self, channel, command):
                node.commands.append(command.decode())

                def run():
                    done = subprocess.run(["/bin/sh", "-c", command.decode()], capture_output=True, timeout=60)
                    channel.sendall(done.stdout)
                    channel.sendall_stderr(done.stderr)
                    channel.send_exit_status(done.returncode)
                    channel.close()
                threading.Thread(target=run, daemon=True).start()
                return True

        while not self.stopped.is_set():
            try:
                client, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            transport = paramiko.Transport(client)
            transport.add_server_key(self.key)
            try:
                transport.start_server(server=Interface())
            except (paramiko.SSHException, EOFError, OSError):
                transport.close()

    def close(self):
        self.stopped.set()
        self.listener.close()
        self.thread.join(5)
        self.restore()


class NodeResetTest(unittest.TestCase):
    """staging-reset.yaml, rehearsal-reset.yaml and cleanup.yaml (AIDepartment#1655, #2249, #2695): a VM node's reset
    and stop, posted to a stand-in for the VM's container, and before any job playbook its host key put in the job's
    known_hosts and proven by one strict SSH connection to a stand-in sshd. Each playbook is copied with the reset's
    address pointed at the stand-in and the node's name at its test address, beside node-host-key.yaml and the pins
    (node-host-keys.yaml, the pins pointed the same way)."""

    def setUp(self):
        import http.server
        import threading
        self.posts = []
        posts = self.posts

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                posts.append(self.path)
                self.send_response(200)
                self.send_header("content-length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.work = tempfile.mkdtemp(prefix="node-reset-")
        self.addCleanup(shutil.rmtree, self.work)
        # The job's home, as Zuul's executor makes it: its known_hosts, which the executor writes the scanned keys to.
        self.home = os.path.join(self.work, "home")
        os.makedirs(os.path.join(self.home, ".ssh"))
        open(self.known_hosts, "w").close()
        self.keys = {node: host_key(self.work, name) for node, name in (
            (STAGING_NODE, "staging_key"), (REHEARSAL_NODE, "rehearsal_key"))}

    @property
    def known_hosts(self):
        return os.path.join(self.home, ".ssh", "known_hosts")

    def node(self, node, key_file=None):
        """A stand-in sshd at the node's test address, with the node's pinned key or another."""
        ssh = SshNode(TEST_ADDRESSES[node], key_file or self.keys[node][0])
        self.addCleanup(ssh.close)
        return ssh

    def copy(self, path, text, wait=None):
        for node, prefix in VM_PATHS.items():
            for action in ("reset", "stop"):
                url = f"http://{node}:8080/{action}"
                self.assertLessEqual(text.count(url), 1, f"at most one {action} of each VM, at the node's own name")
                text = text.replace(url, f"http://127.0.0.1:{self.server.server_port}{prefix}/{action}")
        self.assertNotRegex(text, r":8080/", "a reset or stop of a VM the test does not know")
        for node, address in TEST_ADDRESSES.items():
            text = text.replace(node, address)
        if wait is not None:
            text = text.replace("    delay: 5\n    timeout: 300\n", f"    delay: 0\n    timeout: {wait}\n")
        target = os.path.join(self.work, os.path.basename(path))
        with open(target, "w") as handle:
            handle.write(text)
        return target

    def run_playbook(self, playbook, hosts, pins=None, wait=None):
        """hosts: {inventory name: (node name, stand-in sshd or None)}; pins: node-host-keys.yaml's map, or the run's
        keys."""
        with open(playbook) as handle:
            copy = self.copy(playbook, handle.read(), wait)
        with open(HOST_KEY_TASKS) as handle:
            self.copy(HOST_KEY_TASKS, handle.read(), wait)
        pins = {node: key for node, (_, key) in self.keys.items()} if pins is None else pins
        with open(os.path.join(self.work, "node-host-keys.yaml"), "w") as handle:
            json.dump({"node_host_keys": {TEST_ADDRESSES.get(node, node): key for node, key in pins.items()}}, handle)
        inventory = os.path.join(self.work, "inventory.ini")
        with open(inventory, "w") as handle:
            handle.write("localhost ansible_connection=local\n[all]\n")
            for name, (node, ssh) in hosts.items():
                if ssh is None:
                    handle.write(f"{name} ansible_host={TEST_ADDRESSES.get(node, node)} ansible_connection=local\n")
                else:
                    # As Zuul's inventory has a node it scanned no key for (its executor/server.py).
                    handle.write(f"{name} ansible_host={TEST_ADDRESSES[node]} ansible_port={ssh.port} ansible_connection=ssh "
                                 f"ansible_user=zuul ansible_ssh_common_args='-o StrictHostKeyChecking=false'\n")
        run = tempfile.mkdtemp(prefix="run-", dir=self.work)
        # The job's home and a connection of its own per task (no master left running after the test).
        return ansible(copy, {}, run, inventory=inventory, env={
            "HOME": self.home, "ANSIBLE_SSH_ARGS": "-o ControlMaster=no -o UserKnownHostsFile=" + self.known_hosts,
            "ANSIBLE_HOST_KEY_CHECKING": "True"})

    def pinned(self):
        with open(self.known_hosts) as handle:
            return [line.strip() for line in handle if line.strip()]

    def test_a_job_on_the_staging_node_resets_it_then_pins_and_proves_its_key(self):
        ssh = self.node(STAGING_NODE)
        status, output, _ = self.run_playbook(STAGING_RESET, {"node": (STAGING_NODE, ssh)})
        self.assertEqual(status, 0, output)
        self.assertEqual(self.posts, ["/staging/reset?for=10800"])
        self.assertEqual(self.pinned(), [f"[127.0.0.2]:{ssh.port} {self.keys[STAGING_NODE][1]}"])
        self.assertIn("Prove the node's host key with one SSH connection", output)
        self.assertTrue(any(command.endswith("true") for command in ssh.commands), ssh.commands)

    def test_a_job_on_the_rehearsal_node_resets_it_then_pins_and_proves_its_key(self):
        # aid-gate-rehearsal's nodeset: the rehearsal node alone; with another beside it, that one is left alone.
        ssh = self.node(REHEARSAL_NODE)
        status, output, _ = self.run_playbook(REHEARSAL_RESET, {"node": (OTHER_NODE, None), "rehearsal": (REHEARSAL_NODE, ssh)})
        self.assertEqual(status, 0, output)
        self.assertEqual(self.posts, ["/rehearsal/reset?for=10800"])
        self.assertEqual(self.pinned(), [f"[127.0.0.3]:{ssh.port} {self.keys[REHEARSAL_NODE][1]}"])

    def test_a_vm_with_another_key_fails_the_job(self):
        other, _ = host_key(self.work, "impostor_key")
        for playbook, node in ((STAGING_RESET, STAGING_NODE), (REHEARSAL_RESET, REHEARSAL_NODE)):
            ssh = self.node(node, other)
            status, output, _ = self.run_playbook(playbook, {"node": (node, ssh)})
            self.assertNotEqual(status, 0, output)
            self.assertRegex(output, r"Host key verification failed|REMOTE HOST IDENTIFICATION HAS CHANGED")
            self.assertEqual(ssh.commands, [], "nothing ran on a node whose key is not the pin")

    def test_a_node_with_no_pin_fails_the_job(self):
        ssh = self.node(STAGING_NODE)
        status, output, _ = self.run_playbook(STAGING_RESET, {"node": (STAGING_NODE, ssh)}, pins={REHEARSAL_NODE: self.keys[REHEARSAL_NODE][1]})
        self.assertNotEqual(status, 0, output)
        self.assertIn("no pinned host key for 127.0.0.2", output)
        self.assertEqual(ssh.commands, [])

    def test_a_vm_that_never_answers_ssh_fails_the_job(self):
        import socket
        # An address nothing listens on: the reset is posted, the wait ends, the job fails.
        probe = socket.socket()
        probe.bind(("127.0.0.2", 0))
        port = probe.getsockname()[1]
        probe.close()

        class Silent:
            pass
        silent = Silent()
        silent.port = port
        status, output, _ = self.run_playbook(STAGING_RESET, {"node": (STAGING_NODE, silent)}, wait=2)
        self.assertNotEqual(status, 0, output)
        self.assertIn("Wait for the node's new VM to answer SSH", output)

    def test_a_job_on_other_nodes_resets_and_pins_nothing(self):
        for playbook in (STAGING_RESET, REHEARSAL_RESET):
            status, output, _ = self.run_playbook(playbook, {"node": (OTHER_NODE, None)})
            self.assertEqual(status, 0, output)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.pinned(), [])

    def test_cleanup_resets_the_staging_and_rehearsal_nodes_only(self):
        status, output, _ = self.run_playbook(STAGING_CLEANUP, {"node": (STAGING_NODE, None), "other": (OTHER_NODE, None)})
        self.assertEqual(status, 0, output)
        self.assertEqual(self.posts, ["/staging/reset?for=120"])
        status, output, _ = self.run_playbook(STAGING_CLEANUP, {"node": (OTHER_NODE, None), "rehearsal": (REHEARSAL_NODE, None)})
        self.assertEqual(status, 0, output)
        self.assertEqual(self.posts, ["/staging/reset?for=120", "/rehearsal/reset?for=120"])
        status, output, _ = self.run_playbook(STAGING_CLEANUP, {"other": (OTHER_NODE, None)})
        self.assertEqual(status, 0, output)
        self.assertEqual(self.posts, ["/staging/reset?for=120", "/rehearsal/reset?for=120"], "no reset without either node")
        # Never stopped (AIDepartment#2695): Zuul's executor runs Ansible's setup on every SSH node before a job's first
        # playbook, so the node's next job needs its VM running before the reset in pre.yaml can start one.
        with open(STAGING_CLEANUP) as handle:
            self.assertNotIn(":8080/stop", handle.read(), "a stopped VM fails the next job's setup")
        # Leased briefly (AIDepartment#2695): long enough for a retry's setup, not past the rehearsal VM's start.
        lease = int(self.posts[0].split("for=")[1])
        self.assertLessEqual(lease, 300)

    def test_the_base_job_resets_before_the_checkout_and_after_every_job(self):
        with open(os.path.join(ROOT, "playbooks", "base", "pre.yaml")) as handle:
            pre = handle.read()
        self.assertLess(pre.index("ansible.builtin.assert"), pre.index("import_playbook: staging-reset.yaml"))
        self.assertLess(pre.index("import_playbook: staging-reset.yaml"), pre.index("prepare-workspace-git"))
        self.assertLess(pre.index("ansible.builtin.assert"), pre.index("import_playbook: rehearsal-reset.yaml"))
        self.assertLess(pre.index("import_playbook: rehearsal-reset.yaml"), pre.index("prepare-workspace-git"))
        with open(os.path.join(ROOT, "zuul.d", "jobs.yaml")) as handle:
            jobs = handle.read()
        self.assertIn("      - name: playbooks/base/cleanup.yaml\n        cleanup: true\n", jobs)
        self.assertNotIn("cleanup-run", jobs, "deprecated in Zuul 14.3: a config warning")


MEMORY_START = os.path.join(ROOT, "playbooks", "base", "memory-start.yaml")
MEMORY = os.path.join(ROOT, "playbooks", "base", "memory.yaml")
MEMINFO = "MemTotal:       32227328 kB\nMemFree:         1048576 kB\nMemAvailable:    {} kB\nBuffers:           1024 kB\n"
EVENTS = "low 0\nhigh 0\nmax 3\noom 0\noom_kill 0\noom_group_kill 0\n"


class MemoryRecordTest(unittest.TestCase):
    """memory-start.yaml and memory.yaml (AIDepartment#2694): a pod node's memory record. Each playbook is copied with
    the host's /proc/meminfo, the pod's /sys/fs/cgroup and the node's ~/zuul-output/logs pointed at the test's own
    files; the rest runs as the base job runs it."""

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="memory-")
        self.addCleanup(shutil.rmtree, self.work)
        self.cgroup = os.path.join(self.work, "cgroup")
        self.logs = os.path.join(self.work, "logs")
        os.makedirs(self.cgroup)
        os.makedirs(self.logs)
        self.meminfo = os.path.join(self.work, "meminfo")
        for name, content in {"memory.peak": "1825361920\n", "memory.max": "2147483648\n", "memory.events": EVENTS}.items():
            with open(os.path.join(self.cgroup, name), "w") as handle:
                handle.write(content)

    def run_playbook(self, playbook, label, available):
        if available is None:
            if os.path.exists(self.meminfo):
                os.unlink(self.meminfo)
        else:
            with open(self.meminfo, "w") as handle:
                handle.write(MEMINFO.format(available))
        with open(playbook) as handle:
            text = handle.read()
        paths = {"src: /proc/meminfo": "src: " + self.meminfo, '"/sys/fs/cgroup/': '"' + self.cgroup + "/",
                 " ~/zuul-output/logs/": " " + self.logs + "/"}
        for path, replacement in paths.items():
            if path != '"/sys/fs/cgroup/' or playbook == MEMORY:
                self.assertIn(path, text)
            text = text.replace(path, replacement)
        self.assertNotRegex(text, r"(?m)^[^#]*(/proc/|/sys/|~/)", "a path the test does not know")
        copy = os.path.join(self.work, os.path.basename(playbook))
        with open(copy, "w") as handle:
            handle.write(text)
        inventory = os.path.join(self.work, "inventory.json")
        with open(inventory, "w") as handle:
            json.dump({"all": {"hosts": {"node": {"ansible_connection": "local", "nodepool": {"label": label}}}}}, handle)
        run = tempfile.mkdtemp(prefix="run-", dir=self.work)
        zuul = {"job": "aid-cheap-checks", "pipeline": "check", "build": "0123456789abcdef0123456789abcdef"}
        return ansible(copy, {"zuul": zuul}, run, inventory=inventory)

    def record(self):
        with open(os.path.join(self.logs, "job-memory.json")) as handle:
            return json.load(handle)

    def test_a_pod_node_records_the_host_at_start_and_end_and_the_pods_peak(self):
        status, output, _ = self.run_playbook(MEMORY_START, "aid-check-pod-node", 6000000)
        self.assertEqual(status, 0, output)
        status, output, _ = self.run_playbook(MEMORY, "aid-check-pod-node", 5000000)
        self.assertEqual(status, 0, output)
        record = self.record()
        self.assertEqual({k: record[k] for k in ("version", "label", "job", "pipeline", "build")},
                         {"version": 1, "label": "aid-check-pod-node", "job": "aid-cheap-checks", "pipeline": "check",
                          "build": "0123456789abcdef0123456789abcdef"})
        self.assertEqual(record["start"]["memAvailable"], "MemAvailable:    6000000 kB")
        self.assertEqual(record["end"]["memAvailable"], "MemAvailable:    5000000 kB")
        for moment in ("start", "end"):
            self.assertRegex(record[moment]["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(record["cgroup"], {"memory.peak": "1825361920\n", "memory.max": "2147483648\n",
                                            "memory.events": EVENTS})
        self.assertEqual(sorted(os.listdir(self.logs)), ["job-memory.json"], "the start is folded into the record")

    def test_a_record_without_its_start_says_so(self):
        status, output, _ = self.run_playbook(MEMORY, "aid-gate-pod-node", 5000000)
        self.assertEqual(status, 0, output)
        self.assertIsNone(self.record()["start"])

    def test_other_nodes_get_no_record(self):
        for label in ("aid-staging-node", "aid-rehearsal-node"):
            for playbook in (MEMORY_START, MEMORY):
                status, output, _ = self.run_playbook(playbook, label, 5000000)
                self.assertEqual(status, 0, output)
        self.assertEqual(os.listdir(self.logs), [])

    def test_a_record_that_cant_be_made_never_fails_the_job(self):
        os.unlink(os.path.join(self.cgroup, "memory.peak"))
        status, output, _ = self.run_playbook(MEMORY_START, "aid-post-pod-node", 6000000)
        self.assertEqual(status, 0, output)
        status, output, _ = self.run_playbook(MEMORY, "aid-post-pod-node", 5000000)
        self.assertEqual(status, 0, output)
        self.assertIn("The job's memory record is skipped", output)
        self.assertNotIn("job-memory.json", os.listdir(self.logs))
        os.unlink(os.path.join(self.logs, "job-memory-start.json"))
        # Nor does an unreadable host memory, at the start.
        status, output, _ = self.run_playbook(MEMORY_START, "aid-post-pod-node", None)
        self.assertEqual(status, 0, output)
        self.assertIn("The job's memory record is skipped", output)
        self.assertEqual(os.listdir(self.logs), [])

    def test_the_base_job_records_after_the_output_directories_and_before_the_logs_are_stored(self):
        with open(os.path.join(ROOT, "playbooks", "base", "pre.yaml")) as handle:
            pre = handle.read()
        self.assertLess(pre.index("ensure-output-dirs"), pre.index("import_playbook: memory-start.yaml"))
        with open(os.path.join(ROOT, "zuul.d", "jobs.yaml")) as handle:
            jobs = handle.read()
        self.assertLess(jobs.index("- playbooks/base/memory.yaml\n"), jobs.index("- playbooks/base/post-logs.yaml\n"))
        post_run = jobs[jobs.index("    post-run:\n"):]
        first = [line.strip() for line in post_run.splitlines()[1:] if line.strip().startswith("- ")][0]
        self.assertEqual(first, "- playbooks/base/memory.yaml", "the first post-run: after every playbook of the job's own")
VM_START = os.path.join(ROOT, "playbooks", "vm", "start.yaml")


class VmStartTest(unittest.TestCase):
    """playbooks/vm/start.yaml (AIDepartment#2695): the release gate's start job resets its node's VM with a lease, waits
    until /status says it runs and until its sshd answers, and fails otherwise. Copied with the reset's address pointed at
    a stand-in for the VM's container and the node's name at a stand-in sshd's test address."""

    def setUp(self):
        import http.server
        import threading
        self.posts, self.gets = [], []
        self.running_after = 2
        # Each VM's state as its container reports it: a reset makes it wanted and (after running_after status asks)
        # running, a stop neither; staging's starts as the cleanup leaves it, running and wanted.
        self.vms = {"staging": {"running": True, "wanted": True}, "rehearsal": {"running": False, "wanted": False}}
        self.stop_ignored = False
        test = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def answer(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                test.posts.append(self.path)
                node, action = self.path.split("?")[0].strip("/").split("/")
                if action == "stop":
                    if not test.stop_ignored:
                        test.vms[node] = {"running": False, "wanted": False}
                    return self.answer({"stopped": True, "generation": 1})
                test.vms[node] = {"running": False, "wanted": True}
                self.answer({"reset": True, "generation": 1})

            def do_GET(self):
                test.gets.append(self.path)
                node = self.path.strip("/").split("/")[0]
                state = test.vms[node]
                asks = sum(1 for path in test.gets if path.startswith(f"/{node}/"))
                if state["wanted"] and test.running_after is not None and asks > test.running_after:
                    state["running"] = True
                self.answer(state)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.work = tempfile.mkdtemp(prefix="vm-start-")
        self.addCleanup(shutil.rmtree, self.work)

    def run_start(self, vm_node, ssh_port, **extra):
        with open(VM_START) as handle:
            text = handle.read()
        # The VM container's reset and status: the stand-in, under the node's own path; its sshd: the test address.
        for var, count in (("vm_node", 2), ("vm_stop_before", 2)):
            url = "http://{{ vm_nodes[" + var + "] }}:8080/"
            self.assertEqual(text.count(url), count, f"{var}'s requests, at the node's own name")
            text = text.replace(url, f"http://127.0.0.1:{self.server.server_port}/{{{{ {var} }}}}/")
        self.assertNotIn(":8080/", text, "a VM address the test does not know")
        for node, address in TEST_ADDRESSES.items():
            text = text.replace(node, address)
        copy = os.path.join(self.work, "start.yaml")
        with open(copy, "w") as handle:
            handle.write(text)
        run = tempfile.mkdtemp(prefix="run-", dir=self.work)
        return ansible(copy, {"vm_node": vm_node, "vm_ssh_port": ssh_port, "vm_status_delay": 0, **extra}, run)

    def test_the_staging_vm_is_started_leased_and_waited_for_until_ssh_answers(self):
        key_file, _ = host_key(self.work, "staging_key")
        ssh = SshNode(TEST_ADDRESSES[STAGING_NODE], key_file)
        self.addCleanup(ssh.close)
        status, output, _ = self.run_start("staging", ssh.port)
        self.assertEqual(status, 0, output)
        self.assertEqual(self.posts, ["/staging/reset?for=3600"])
        self.assertEqual(len(self.gets), 3, "status asked until it said running")
        self.assertEqual(self.vms["rehearsal"], {"running": False, "wanted": False}, "the other VM left alone")
        self.assertIn("Wait until its sshd answers", output)

    def test_the_rehearsal_vm_likewise(self):
        key_file, _ = host_key(self.work, "rehearsal_key")
        ssh = SshNode(TEST_ADDRESSES[REHEARSAL_NODE], key_file)
        self.addCleanup(ssh.close)
        status, output, _ = self.run_start("rehearsal", ssh.port, vm_stop_before="staging")
        self.assertEqual(status, 0, output)
        # One release VM at a time: staging's, left running by its cleanup's lease, stopped and seen stopped first.
        self.assertEqual(self.posts, ["/staging/stop", "/rehearsal/reset?for=3600"])
        self.assertEqual(self.gets[0], "/staging/status", "staging seen stopped before the rehearsal's reset")
        self.assertEqual(self.vms["staging"], {"running": False, "wanted": False})

    def test_a_vm_that_never_runs_fails_the_job(self):
        self.running_after = None
        status, output, _ = self.run_start("staging", 22, vm_status_retries=2)
        self.assertNotEqual(status, 0, output)
        self.assertEqual(len(self.gets), 3)

    def test_a_vm_whose_sshd_never_answers_fails_the_job(self):
        import socket
        probe = socket.socket()
        probe.bind((TEST_ADDRESSES[STAGING_NODE], 0))
        port = probe.getsockname()[1]
        probe.close()
        status, output, _ = self.run_start("staging", port, vm_ssh_timeout=2)
        self.assertNotEqual(status, 0, output)
        self.assertIn("Wait until its sshd answers", output)

    def test_only_the_two_vm_nodes(self):
        for vm_node, extra in (("other", {}), ("rehearsal", {"vm_stop_before": "other"}), ("rehearsal", {"vm_stop_before": "rehearsal"})):
            status, output, _ = self.run_start(vm_node, 22, **extra)
            self.assertNotEqual(status, 0, output)
            self.assertIn("vm_node must be one of", output)
        self.assertEqual(self.posts, [])

    def test_the_handoff_from_staging_cleanup_to_the_rehearsal_start_never_has_two_vms(self):
        """Staging's cleanup leaves a fresh VM leased for two minutes; the rehearsal's start must not start its VM while
        that one runs (Artifex-Prime's review of #54)."""
        with open(STAGING_CLEANUP) as handle:
            cleanup = handle.read()
        url = "http://staging-node.zuul-staging.svc.cluster.local:8080/reset?for="
        self.assertIn(url, cleanup, "staging's cleanup still leaves a leased VM: the case this guards")
        # A staging VM that doesn't stop holds the rehearsal back: the job fails rather than start a second VM.
        self.stop_ignored = True
        status, output, _ = self.run_start("rehearsal", 22, vm_stop_before="staging", vm_status_retries=2, vm_ssh_timeout=3)
        self.assertNotEqual(status, 0, output)
        self.assertEqual(self.posts, ["/staging/stop"], "no rehearsal reset while staging's VM runs")
        self.assertEqual(self.vms["staging"], {"running": True, "wanted": True})

    def test_the_rehearsal_start_job_stops_staging_first(self):
        import yaml
        jobs = {item["job"]["name"]: item["job"] for item in yaml.safe_load(open(os.path.join(ROOT, "zuul.d", "vm.yaml"))) if "job" in item}
        self.assertEqual(jobs["aid-gate-start-rehearsal"]["vars"], {"vm_node": "rehearsal", "vm_stop_before": "staging"})
        self.assertEqual(jobs["aid-gate-start-staging"]["vars"], {"vm_node": "staging"})


class NodeHostKeyConfigTest(unittest.TestCase):
    """The two VM labels alone go unscanned, and their keys are pinned in one place (AIDepartment#2695)."""

    def test_only_the_two_vm_labels_skip_the_launchers_scan_and_no_host_key_is_left_in_the_providers(self):
        import yaml
        with open(os.path.join(ROOT, "zuul.d", "providers.yaml")) as handle:
            items = yaml.safe_load(handle)
        unscanned, keys = [], []
        for item in items:
            for kind, body in item.items():
                for label in (body.get("labels") or []) if isinstance(body, dict) else []:
                    if isinstance(label, dict) and label.get("host-key-checking") is False:
                        unscanned.append(label["name"])
                if kind == "label" and "host-key-checking" in body:
                    self.fail(f"a top-level label takes no host-key-checking (Zuul's LabelParser): {body['name']}")
                if kind == "provider":
                    keys += [node["name"] for node in body.get("nodes") or [] if "host-key" in node]
        self.assertEqual(sorted(unscanned), ["aid-rehearsal-node", "aid-staging-node"])
        self.assertEqual(keys, [], "Zuul 14.3.0 ignores a static node's host-key: the pins are node-host-keys.yaml's")

    def test_the_pins_are_the_two_vm_nodes_keys(self):
        import yaml
        with open(HOST_KEYS) as handle:
            pins = yaml.safe_load(handle)["node_host_keys"]
        self.assertEqual(sorted(pins), sorted([REHEARSAL_NODE, STAGING_NODE]))
        for node, key in pins.items():
            self.assertRegex(key, r"^ssh-ed25519 [A-Za-z0-9+/]+={0,2}$", node)

    def test_the_rehearsals_own_playbooks_connect_strictly(self):
        import yaml
        for name in ("candidate.yaml", "rehearse.yaml"):
            with open(os.path.join(ROOT, "playbooks", "rehearsal", name)) as handle:
                plays = yaml.safe_load(handle)
            for play in plays:
                if play.get("hosts") == "rehearsal":
                    self.assertEqual(play.get("vars", {}).get("ansible_ssh_common_args"), "-o StrictHostKeyChecking=yes", name)


if __name__ == "__main__":
    unittest.main()
