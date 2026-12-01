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
import json
import os
import pathlib
import shutil
import signal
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
import json, os, sys, time
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
mode = os.environ["FAKE_MODE"]
if mode == "hang":
    time.sleep(60)
marker = sys.argv[-2].endswith(".last-backup")
sys.exit(23 if mode == "fail" or (mode == "marker" and marker) else 0)
"""

# Runs the real script as if on big-storage, with /backups inside the test tree.
AS_BIG_STORAGE = """
import importlib.util, os, pathlib, socket, sys
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("csb", sys.argv[1])
csb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(csb)
socket.gethostname = lambda: "big-storage"
os.path.ismount = lambda p: os.environ["FAKE_MODE"] != "unmounted"
csb.BACKUP_ROOT = pathlib.Path(sys.argv[2])
sys.exit(csb.run())
"""

OTHER = "other.example: last backup long ago"


def run_script(mode: str, local: bool):
    """Run the script with a stand-in rsync; return what it did and left behind."""
    with tempfile.TemporaryDirectory(dir=HERE) as td:
        home = pathlib.Path(td)
        (home / "bin").mkdir()
        fake = home / "bin/rsync"
        fake.write_text(FAKE_RSYNC)
        fake.chmod(0o755)
        for src, _name in csb.SOURCES:
            path = home / src.removeprefix("~/")
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.suffix:
                path.write_text("x")
            else:
                path.mkdir()
        (home / "elsewhere").mkdir()
        (home / ".claude/projects/linked").symlink_to(home / "elsewhere")
        root = home / "backups"
        dest = root / "big-storage.welland.mithis.com/claude-sessions"
        dest.mkdir(parents=True)
        dest.chmod(0o755)
        if mode != "nokey":
            (home / ".ssh/keys").mkdir(parents=True)
            (home / ".ssh/keys/claude-sessions-backup").write_text("")
        state = home / "state/claude-sessions-backup"
        state.mkdir(parents=True)
        (state / "last-success").write_text("2026-01-01T00:00:00Z\n")
        (state / "warning").write_text(f"claude-sessions-backup: {OTHER}\n")
        log = home / "log"
        script = os.path.join(HERE, "claude-sessions-backup.py")
        if local:
            (home / "wrap.py").write_text(AS_BIG_STORAGE)
            cmd = [sys.executable, str(home / "wrap.py"), script, str(root)]
        else:
            # A fixed hostname, so this never takes big-storage's local path.
            (home / "wrap.py").write_text(
                AS_BIG_STORAGE.replace('"big-storage"', '"test.example"')
            )
            cmd = [sys.executable, str(home / "wrap.py"), script, str(root)]
        env = {
            **os.environ,
            "HOME": td,
            "XDG_STATE_HOME": str(home / "state"),
            "PATH": f"{home}/bin:{os.environ['PATH']}",
            "SSH_AUTH_SOCK": "",
            "FAKE_LOG": str(log),
            "FAKE_MODE": mode,
        }
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        try:
            if mode == "hang":
                deadline = time.monotonic() + 20
                while not log.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                proc.terminate()
            out, _ = proc.communicate(timeout=30)
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        calls = log.read_text().splitlines() if log.exists() else []
        return {
            "home": td,
            "code": proc.returncode,
            "out": out,
            "calls": [json.loads(c) for c in calls],
            "warning": (state / "warning").read_text(),
            "failing": (state / "failing-since").exists(),
            "mode": dest.stat().st_mode & 0o777,
            "stamped": (dest / ".last-backup").exists(),
        }


def expected_calls(home: str, local: bool):
    """Every rsync command a successful run must issue, in order, exactly."""
    opts = list(csb.RSYNC_OPTS)
    dst = f"{home}/backups/big-storage.welland.mithis.com/claude-sessions/"
    if not local:
        key = f"{home}/.ssh/keys/claude-sessions-backup"
        opts += ["-z", "-e", csb.SSH.replace(str(csb.KEY), key)]
        dst = f"tim@{csb.BACKUP_HOST}:"
    h = f"{home}/"
    return [
        [*opts, "--exclude=/linked", f"{h}.claude/projects/", f"{dst}projects/"],
        [*opts, f"{h}elsewhere/", f"{dst}projects/linked/"],
        [*opts, f"{h}.claude/history.jsonl", f"{dst}./"],
        [*opts, f"{h}.claude/todos/", f"{dst}todos/"],
        [
            *opts,
            f"{h}.config/superpowers/conversation-archive/",
            f"{dst}conversation-archive/",
        ],
        [*opts, f"{h}.config/Claude/", f"{dst}claude-desktop/"],
    ]


def test_main_outcomes():
    """What does each way of ending send, and what state does it leave?"""
    codes = {"ok": 0, "fail": 1, "marker": 1, "hang": 143, "nokey": 2, "unmounted": 2}
    runs = [(m, False) for m in ("ok", "fail", "marker", "hang", "nokey")]
    runs += [(m, True) for m in ("ok", "fail", "hang", "unmounted")]
    for mode, local in runs:
        where = f"{mode}/{'local' if local else 'ssh'}"
        r = run_script(mode, local)
        ok = mode == "ok"
        case(f"{where}: exit status", r["code"] == codes[mode], r)
        case(f"{where}: failing-since only on failure", r["failing"] != ok, r)
        case(
            f"{where}: this machine warned about only on failure",
            ("this machine last succeeded 2026-01-01" in r["warning"]) != ok,
            r,
        )
        if mode in ("hang", "nokey", "unmounted"):
            case(
                f"{where}: warnings about other machines kept", OTHER in r["warning"], r
            )
        if local:
            case(f"{where}: .last-backup only on success", r["stamped"] == ok, r)
            if mode != "unmounted":
                case(f"{where}: destination made 0700", r["mode"] == 0o700, r)
        elif mode in ("ok", "fail", "hang"):
            sent = any(c[-2].endswith(".last-backup") for c in r["calls"])
            case(f"{where}: marker only after success", sent == ok, r)
        if ok:
            want = expected_calls(r["home"], local)
            case(f"{where}: exact rsync commands", r["calls"][: len(want)] == want, r)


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
