#!/usr/bin/env python3
"""Tests for claude-sessions-backup.py's planning and staleness logic.

Self-contained / stdlib-only to match the script it tests -- run with:
    uv run python bin/test_claude_sessions_backup.py
Exits non-zero if any case fails; prints one line per case.

plan_jobs() is the unit under test for the transfer layout because every bug
this script has had was in the rsync arguments (a dropped trailing slash that
nested projects/projects/, a named single-file destination that rrsync 3.5.0
rejects, symlinked project directories copied as links), and those can be
checked without a network. Real rsync is used for the end-to-end layout case.
"""

import datetime
import importlib.util
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def _load():
    spec = importlib.util.spec_from_file_location(
        "claude_sessions_backup", os.path.join(HERE, "claude-sessions-backup.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


csb = _load()
UTC = datetime.UTC
FAILED = []


def case(name, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'' if ok else ': ' + str(detail)}")
    if not ok:
        FAILED.append(name)


DESKTOP_FILES = [
    "claude-code-sessions/acct/org/local_1.json",
    "claude_desktop_config.json",
    "config.json",
    "Cookies",
    "Cookies-journal",
    "Cache/x",
    "Code Cache/js/x",
    "Local Storage/leveldb/000003.log",
    "claude-code/2.1.325/claude",
    "vm_bundles/claudevm.bundle/sessiondata.img",
    "declarative.db",
    "top.lock",
    "top.tmp",
    "scratch-workspaces/a/uv.lock",
    "scratch-workspaces/a/x.tmp",
    "dir.tmp/x",
]


def make_tree(root: pathlib.Path):
    """A home-like tree: a projects dir with one real and one symlinked project."""
    projects = root / "claude" / "projects"
    (projects / "-home-real").mkdir(parents=True)
    (projects / "-home-real" / "a.jsonl").write_text("real\n")
    other = root / "claude-other" / "projects" / "-home-linked"
    other.mkdir(parents=True)
    (other / "b.jsonl").write_text("linked\n")
    (projects / "-home-linked").symlink_to(other)
    (projects / "odd[name]").mkdir()
    (root / "claude" / "history.jsonl").write_text("history\n")
    # A Claude Desktop config dir. Every file must arrive, whatever its name.
    desktop = root / "desktop"
    for name in DESKTOP_FILES:
        f = desktop / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"content of {name}\n")
        f.chmod(0o600)
    return [
        (str(projects), "projects"),
        (str(root / "claude" / "history.jsonl"), "history.jsonl"),
        (str(root / "claude" / "todos"), "todos"),
        (str(desktop), "claude-desktop"),
    ]


def test_plan_shapes():
    with tempfile.TemporaryDirectory(dir=HERE) as td:
        root = pathlib.Path(td)
        sources = make_tree(root)
        jobs = csb.plan_jobs(sources, "tim@host:")
        by_dest = {
            dest: (label, extra, src) for label, extra, src, dest in jobs if dest
        }
        case(
            "directory source ends in a slash",
            by_dest["tim@host:projects/"][2].endswith("/projects/"),
        )
        case("directory destination is its own name", "tim@host:projects/" in by_dest)
        case(
            "symlinked project is excluded from the main transfer",
            by_dest["tim@host:projects/"][1] == ["--exclude=/-home-linked"],
            by_dest["tim@host:projects/"][1],
        )
        linked = by_dest.get("tim@host:projects/-home-linked/")
        case(
            "symlinked project is sent from its resolved path",
            linked is not None
            and linked[2] == str(root / "claude-other/projects/-home-linked") + "/",
            linked,
        )
        case(
            "a file is sent into the directory, never to a name",
            by_dest["tim@host:./"][2].endswith("/history.jsonl"),
        )
        case(
            "a missing source is reported, not transferred",
            [j for j in jobs if j[2] is None] == [(sources[2][0], None, None, None)],
        )
        case(
            "local prefix builds absolute destinations",
            csb.plan_jobs(sources, "/b/m/")[0][3] == "/b/m/projects/",
        )


def test_escape():
    case(
        "filter metacharacters are escaped",
        csb.rsync_escape("a[b]*?\\") == "a\\[b]\\*\\?\\\\",
    )


def test_real_rsync_layout():
    """Run the planned jobs twice with real rsync: flat layout, files updated in place."""
    if shutil.which("rsync") is None:
        print("skip real rsync layout: rsync not installed")
        return
    with tempfile.TemporaryDirectory(dir=HERE) as td:
        root = pathlib.Path(td)
        sources = make_tree(root)
        dest = root / "dest"
        dest.mkdir()
        for round_no in (1, 2):
            (root / "claude" / "history.jsonl").write_text("history\n" * round_no)
            if round_no == 2:
                (root / "desktop/top.lock").unlink()
                shutil.rmtree(root / "claude/projects/-home-real")
            for _label, extra, src, dst in csb.plan_jobs(sources, f"{dest}/"):
                if src is None:
                    continue
                r = subprocess.run(
                    ["rsync", *csb.RSYNC_OPTS, *extra, src, dst],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                case(
                    f"round {round_no}: rsync {dst[len(str(dest)) :]} exits 0",
                    r.returncode == 0,
                    r.stderr,
                )
        case(
            "no nested projects/projects", not (dest / "projects" / "projects").exists()
        )
        case(
            "real project copied",
            (dest / "projects/-home-real/a.jsonl").read_text() == "real\n",
        )
        linked = dest / "projects/-home-linked"
        case(
            "linked project copied as a directory",
            linked.is_dir() and not linked.is_symlink(),
        )
        case(
            "linked project content copied",
            (linked / "b.jsonl").read_text() == "linked\n",
        )
        case(
            "file lands at the top level",
            (dest / "history.jsonl").read_text() == "history\n" * 2,
        )
        desk = dest / "claude-desktop"
        bad = [
            n
            for n in DESKTOP_FILES
            if not (desk / n).is_file()
            or (desk / n).read_text() != f"content of {n}\n"
            or (desk / n).stat().st_mode & 0o777 != 0o600
        ]
        case("every desktop file arrives, with its mode, and stays", not bad, bad)


def test_config():
    case(
        "SOURCES is exactly what must be backed up, Desktop last",
        csb.SOURCES
        == [
            ("~/.claude/projects", "projects"),
            ("~/.claude/history.jsonl", "history.jsonl"),
            ("~/.claude/todos", "todos"),
            ("~/.config/superpowers/conversation-archive", "conversation-archive"),
            ("~/.config/Claude", "claude-desktop"),
        ],
    )
    case(
        "RSYNC_OPTS has nothing that filters, deletes or truncates",
        csb.RSYNC_OPTS
        == [
            "-a",
            "--sparse",
            "--partial-dir=.rsync-partial",
            "--timeout=900",
            "--stats",
        ],
    )
    case("only 0 and 24 count as success", csb.RSYNC_OK == (0, 24))
    case("ssh ignores the user's config", "-F /dev/null" in csb.SSH)


# A stand-in rsync: logs its arguments, then fails or hangs as the test asks.
FAKE_RSYNC = """#!/usr/bin/env python3
import os, sys, time
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
if os.environ["FAKE_MODE"] == "hang":
    time.sleep(60)
sys.exit(23 if os.environ["FAKE_MODE"] == "fail" else 0)
"""


def test_main_outcomes():
    """Run the real script with a stand-in rsync: what state does each ending leave?"""
    if socket.gethostname().split(".")[0] == "big-storage":
        # main() copies locally there, so this would touch the real /backups.
        print("skip main() outcomes: this is the backup server")
        return
    for mode in ("ok", "fail", "hang", "nokey"):
        with tempfile.TemporaryDirectory(dir=HERE) as td:
            home = pathlib.Path(td)
            (home / "bin").mkdir()
            fake = home / "bin/rsync"
            fake.write_text(FAKE_RSYNC)
            fake.chmod(0o755)
            (home / ".claude/projects").mkdir(parents=True)
            if mode != "nokey":
                (home / ".ssh/keys").mkdir(parents=True)
                (home / ".ssh/keys/claude-sessions-backup").write_text("")
            state = home / "state/claude-sessions-backup"
            log = home / "log"
            env = {
                **os.environ,
                "HOME": td,
                "XDG_STATE_HOME": str(home / "state"),
                "PATH": f"{home}/bin:{os.environ['PATH']}",
                "FAKE_LOG": str(log),
                "FAKE_MODE": mode,
            }
            state.mkdir(parents=True)
            (state / "last-success").write_text("2026-01-01T00:00:00Z\n")
            proc = subprocess.Popen(
                [sys.executable, os.path.join(HERE, "claude-sessions-backup.py")],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            if mode == "hang":
                deadline = time.monotonic() + 20
                while not log.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                proc.terminate()
            out, _ = proc.communicate(timeout=30)
            want = {"ok": 0, "fail": 1, "hang": 143, "nokey": 2}[mode]
            case(f"{mode}: exit status {want}", proc.returncode == want, out)
            calls = log.read_text() if log.exists() else ""
            case(
                f"{mode}: marker sent only after success",
                (".last-backup" in calls) == (mode == "ok"),
                calls,
            )
            warning = state / "warning"
            stale = (
                warning.exists() and "last succeeded 2026-01-01" in warning.read_text()
            )
            case(f"{mode}: warning shown only on failure", stale == (mode != "ok"), out)
            case(
                f"{mode}: failing-since recorded only on failure",
                (state / "failing-since").exists() == (mode != "ok"),
            )


def test_stale_machines():
    with tempfile.TemporaryDirectory(dir=HERE) as td:
        root = pathlib.Path(td)
        now = datetime.datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
        for name, stamp in [
            ("fresh.example", "2026-11-18T11:00:00Z"),
            ("old.example", "2026-09-29T16:32:52Z"),
            ("self.example", "2026-01-01T00:00:00Z"),
            ("junk.example", "not a date"),
        ]:
            d = root / name / "claude-sessions"
            d.mkdir(parents=True)
            (d / ".last-backup").write_text(stamp + "\n")
        (root / "no-backup.example").mkdir()
        got = csb.stale_machines(root, now, skip="self.example")
        case(
            "fresh machine is not reported",
            not any("fresh.example" in w for w in got),
            got,
        )
        case(
            "stale machine is reported with its age",
            any(w.startswith("old.example") and "49 days" in w for w in got),
            got,
        )
        case("this machine is skipped", not any("self.example" in w for w in got), got)
        case(
            "unparseable marker is reported",
            any(w.startswith("junk.example") for w in got),
            got,
        )
        case("machines without a backup dir are ignored", len(got) == 2, got)


def test_update_state():
    with tempfile.TemporaryDirectory(dir=HERE) as td:
        csb.STATE_DIR = pathlib.Path(td) / "state"
        t0 = datetime.datetime(2026, 11, 1, 0, 0, tzinfo=UTC)
        day = datetime.timedelta(days=1)
        warning = csb.STATE_DIR / "warning"
        case(
            "success gives no warning",
            csb.update_state(True, t0, []) == [] and warning.read_text() == "",
        )
        case(
            "a recent failure gives no warning",
            csb.update_state(False, t0 + day, []) == [],
        )
        got = csb.update_state(False, t0 + 3 * day, [])
        case(
            "a long failure warns with the last success",
            len(got) == 1 and "2026-11-01" in got[0],
            got,
        )
        case(
            "the warning file carries it",
            warning.read_text().startswith("claude-sessions-backup: this machine"),
        )
        got = csb.update_state(True, t0 + 4 * day, ["other.example: stale"])
        case(
            "success clears it but keeps other machines",
            got == ["other.example: stale"],
            got,
        )
        (csb.STATE_DIR / "last-success").unlink()
        csb.update_state(False, t0 + 5 * day, [])
        got = csb.update_state(False, t0 + 8 * day, [])
        case(
            "never-succeeded machine warns from its first failure",
            len(got) == 1 and "failing since" in got[0],
            got,
        )


if __name__ == "__main__":
    test_plan_shapes()
    test_escape()
    test_real_rsync_layout()
    test_config()
    test_main_outcomes()
    test_stale_machines()
    test_update_state()
    if FAILED:
        print(f"\n{len(FAILED)} case(s) failed")
        sys.exit(1)
    print("\nall cases passed")
