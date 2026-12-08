"""Tests for claude-managed-settings.py: when an installed file may be replaced."""

import importlib.util
import pathlib
import subprocess

spec = importlib.util.spec_from_file_location(
    "claude_managed_settings",
    pathlib.Path(__file__).with_name("claude-managed-settings.py"),
)
cms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cms)


def test_decide():
    assert cms.decide(b"new", None, []) == "install"
    assert cms.decide(b"new", b"new", []) == "same"
    assert cms.decide(b"new", b"old", [b"new", b"old"]) == "upgrade"
    assert cms.decide(b"new", b"mine", [b"new", b"old"]) == "differs"


def git(repo, *args):
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
    )


def test_earlier_versions_come_from_git_history(tmp_path):
    f = tmp_path / cms.RELATIVE
    f.parent.mkdir()
    git(tmp_path, "init", "-q")
    for content in (b"one\n", b"two\n"):
        f.write_bytes(content)
        git(tmp_path, "add", "-A")
        git(tmp_path, "commit", "-q", "-m", "v")
    assert list(cms.earlier_versions(tmp_path)) == [b"two\n", b"one\n"]


def test_hand_changed_file_is_left(tmp_path):
    f = tmp_path / cms.RELATIVE
    f.parent.mkdir()
    git(tmp_path, "init", "-q")
    f.write_bytes(b"one\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "v")
    dest = tmp_path / "installed.json"
    dest.write_bytes(b"mine\n")
    run = subprocess.run(
        [str(pathlib.Path(cms.__file__)), str(tmp_path), "--dest", str(dest)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 1 and "not overwriting" in run.stderr
    assert dest.read_bytes() == b"mine\n"


if __name__ == "__main__":
    import sys
    import tempfile

    test_decide()
    for test in (
        test_earlier_versions_come_from_git_history,
        test_hand_changed_file_is_left,
    ):
        with tempfile.TemporaryDirectory(dir=pathlib.Path(__file__).parent) as d:
            test(pathlib.Path(d))
    print("test_claude_managed_settings: OK")
    sys.exit(0)
