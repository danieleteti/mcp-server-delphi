"""A real identity provider in Docker for the authorization suites.

Every container started here:

- runs an image pinned by digest (a tag can be moved, a digest cannot);
- publishes its port on 127.0.0.1 only, on a free port chosen at start: nothing
  is reachable from the network, and a busy port does not make the run fail;
- runs without Linux capabilities, with no-new-privileges and limits on memory
  and processes;
- carries the label LABEL and is removed when the suite ends, also on Ctrl+C or
  an exception (``--rm`` plus an explicit ``docker rm -f`` in ``__exit__`` and
  at interpreter exit); containers left by a run that was killed outright are
  removed by the next run;
- holds no real credential: users, client secrets and keys exist only inside it.

``docker_available()`` tells the suites whether to run or to skip.
"""
import atexit
import secrets
import shutil
import socket
import subprocess
import time

import requests

LABEL = "mcp-server-delphi.test-idp"

# mock-oauth2-server 7.0.2 (NAV IT): OAuth 2.0 / OpenID Connect, no login page
# (interactiveLogin false), PKCE verified, claims per token request
MOCK_OAUTH2_IMAGE = ("ghcr.io/navikt/mock-oauth2-server"
                     "@sha256:95966a61e512c003daa3c884623665c2bbf04f46f85ce97d7ee659384d804202")
# Keycloak 26.7
KEYCLOAK_IMAGE = ("quay.io/keycloak/keycloak"
                  "@sha256:37dbaf6f0722c9ec246335f36e1ef8b2e6cb960f7c27e0d8c615121a3d475a85")

HARDENING = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "512"]

_started = set()


def _docker(*args: str, timeout: float = 60, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, check=check)


def docker_available() -> str:
    """'' when Docker can run containers, otherwise why not."""
    if shutil.which("docker") is None:
        return "the docker command is not installed"
    try:
        result = _docker("info", "--format", "{{.ServerVersion}}", timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"docker info failed: {e}"
    if result.returncode != 0:
        return "the Docker daemon is not running: " + (result.stderr.strip().splitlines() or ["?"])[-1]
    return ""


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def remove_leftovers():
    """Removes the containers of earlier runs that were killed before cleaning up."""
    ids = _docker("ps", "-aq", "--filter", f"label={LABEL}").stdout.split()
    if ids:
        _docker("rm", "-f", *ids)


def _remove(name: str):
    try:
        _docker("rm", "-f", name, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        pass
    _started.discard(name)


@atexit.register
def _remove_all():
    for name in list(_started):
        _remove(name)


class Container:
    """``with Container(image, 8080, ready_path) as c:`` starts the image and
    waits until ``c.url + ready_path`` answers 200."""

    def __init__(self, image: str, container_port: int, ready_path: str, *,
                 env: dict = None, args: list = None, mounts: list = None,
                 extra: list = None, memory: str = "768m", ready_timeout: float = 120):
        self.image = image
        self.container_port = container_port
        self.ready_path = ready_path
        self.env = env or {}
        self.args = args or []
        self.mounts = mounts or []          # (host path, container path), read-only
        self.extra = extra or []
        self.memory = memory
        self.ready_timeout = ready_timeout
        self.port = free_port()
        self.name = "mcp-test-idp-" + secrets.token_hex(4)
        self.url = f"http://127.0.0.1:{self.port}"

    def __enter__(self):
        remove_leftovers()
        cmd = ["run", "-d", "--rm", "--name", self.name, "--label", LABEL,
               "-p", f"127.0.0.1:{self.port}:{self.container_port}",
               "--memory", self.memory, *HARDENING, *self.extra]
        for key, value in self.env.items():
            cmd += ["-e", f"{key}={value}"]
        for host, inside in self.mounts:
            cmd += ["-v", f"{host}:{inside}:ro"]
        cmd += [self.image, *self.args]
        result = _docker(*cmd, timeout=600)   # the first run pulls the image
        if result.returncode != 0:
            raise RuntimeError("docker run failed: " + result.stderr.strip())
        _started.add(self.name)
        deadline = time.time() + self.ready_timeout
        while time.time() < deadline:
            try:
                if requests.get(self.url + self.ready_path, timeout=2).status_code == 200:
                    return self
            except requests.exceptions.RequestException:
                pass
            if _docker("inspect", "-f", "{{.State.Running}}", self.name).stdout.strip() != "true":
                logs = _docker("logs", self.name).stdout[-2000:]
                _remove(self.name)
                raise RuntimeError(f"the container {self.image} stopped while starting:\n{logs}")
            time.sleep(0.5)
        logs = _docker("logs", "--tail", "40", self.name).stdout
        _remove(self.name)
        raise RuntimeError(f"{self.url}{self.ready_path} not ready in {self.ready_timeout} s:\n{logs}")

    def stop(self):
        """Stops the identity provider before the suite ends (to test an IdP that is down)."""
        _remove(self.name)

    def __exit__(self, *exc):
        _remove(self.name)
