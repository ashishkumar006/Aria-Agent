"""The optional container backend for the sandbox.

The Job Object is a resource boundary, not a security boundary. With
ARIA_SANDBOX_BACKEND=docker, run_python executes inside a throwaway container
with no network by default and only the work directory mounted. These pin the
argv construction and the backend selection (the actual docker run needs a
daemon and is not exercised here).
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

sandbox = pytest.importorskip("sandbox")


def test_default_argv_is_isolated():
    argv = sandbox.docker_argv("python:3.11-slim", ["python", "main.py"],
                               r"C:\work", {"PATH": "/x"}, 1024, 24, "none")
    assert argv[:3] == ["docker", "run", "--rm"]
    assert argv[argv.index("--network") + 1] == "none"          # no network
    assert any(a.endswith(":/work") and r"C:\work" in a for a in argv)  # only workdir
    assert argv[argv.index("-w") + 1] == "/work"
    assert argv[argv.index("--memory") + 1] == "1024m"
    assert argv[argv.index("--pids-limit") + 1] == "24"
    assert "-e" in argv and "PATH=/x" in argv
    # image, then the inner command, at the end
    assert argv[-3:] == ["python:3.11-slim", "python", "main.py"]


def test_named_container_for_kill():
    argv = sandbox.docker_argv("img", ["true"], "/w", name="aria-sbx-1")
    assert argv[argv.index("--name") + 1] == "aria-sbx-1"


def test_backend_defaults_to_jobobject(monkeypatch):
    monkeypatch.delenv("ARIA_SANDBOX_BACKEND", raising=False)
    assert sandbox._backend() == "jobobject"


def test_docker_only_when_installed(monkeypatch):
    monkeypatch.setenv("ARIA_SANDBOX_BACKEND", "docker")
    monkeypatch.setattr(sandbox.shutil, "which", lambda _: None)
    assert sandbox._backend() == "jobobject"          # opted in but absent
    monkeypatch.setattr(sandbox.shutil, "which", lambda _: "C:/docker.exe")
    assert sandbox._backend() == "docker"


def test_network_opt_in():
    argv = sandbox.docker_argv("img", ["true"], "/w", network="host")
    assert argv[argv.index("--network") + 1] == "host"
