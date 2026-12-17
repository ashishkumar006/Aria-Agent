"""run_python must persist written files so a reported path stays openable.

Live: the coder wrote `downloads/reversed_array.json` INSIDE the sandbox temp
cwd; the agent printed that path, and the temp dir was deleted on return, so the
user could not open it. With `persist_dir`, every file is copied out first and
its entry carries the absolute `path` and `rel`.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

sandbox = pytest.importorskip("sandbox")


def test_written_files_are_persisted_with_a_real_path(tmp_path):
    code = ("import os\n"
            "os.makedirs('downloads', exist_ok=True)\n"
            "open('downloads/out.json', 'w').write('hi')\n"
            "print('ok')\n")
    out = sandbox.run_python(code, persist_dir=tmp_path / "keep")
    entries = out["files_written"]
    assert entries, out
    e = next(f for f in entries if f["rel"] == "downloads/out.json")
    assert e["size_bytes"] == 2
    p = Path(e["path"])
    assert p.exists() and p.read_text() == "hi"


def test_without_persist_dir_there_is_no_path(tmp_path):
    out = sandbox.run_python("open('y.txt', 'w').write('z')")
    assert out["files_written"]
    assert "path" not in out["files_written"][0]


@pytest.mark.skipif(not any(k in __import__("os").environ for k in
                            ("HOME", "USERPROFILE", "HOMEDRIVE")),
                    reason="no home-directory env vars on this machine")
def test_path_home_resolves_inside_the_sandbox():
    # Live (s8-2162ee32): `Path.home()` raised "Could not determine home
    # directory." because the env whitelist carried HOME (absent on Windows)
    # but not USERPROFILE/HOMEDRIVE/HOMEPATH.
    out = sandbox.run_python(
        "from pathlib import Path\nprint(Path.home())\n")
    assert out["exit_code"] == 0, out
    assert out["stdout"].strip()
