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

import contextlib
import datetime
import importlib.util
import io
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time

# bin/ is on PATH via setup.sh's symlinks: leave no __pycache__ behind in it.
sys.dont_write_bytecode = True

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


def call_run():
    """csb.run(), giving this process its SIGTERM handler back afterwards."""
    before = signal.getsignal(signal.SIGTERM)
    try:
        return csb.run()
    finally:
        signal.signal(signal.SIGTERM, before)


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
    # What Claude Desktop keeps while it runs: a link to a socket in /tmp (a
    # fifo stands in for it). Left out by --safe-links, and nothing to report.
    os.mkfifo(root / "singleton")
    (desktop / "SingletonSocket").symlink_to(root / "singleton")
    # A source with top-level excludes, for the filter mechanism itself (no
    # real source has filters). An excluded entry that is a symlink to a
    # directory elsewhere must not be followed by plan_jobs' separate
    # linked-directory job.
    elsewhere = root / "elsewhere-local-storage"
    elsewhere.mkdir()
    (elsewhere / "leveldb").write_text("session token\n")
    filtered = root / "filtered"
    (filtered / "Cache").mkdir(parents=True)
    (filtered / "Cache/x").write_text("cache\n")
    (filtered / "sub/Cache").mkdir(parents=True)
    (filtered / "sub/Cache/keep").write_text("kept\n")
    (filtered / "Linked dir").symlink_to(elsewhere)
    return [
        (str(projects), "projects", []),
        (str(root / "claude" / "history.jsonl"), "history.jsonl", []),
        (str(root / "claude" / "todos"), "todos", []),
        (str(desktop), "claude-desktop", []),
        (str(filtered), "filtered", ["--exclude=/Cache", "--exclude=/Linked*"]),
    ]


def test_plan_shapes():
    with tempfile.TemporaryDirectory(dir=HERE) as td:
        root = pathlib.Path(td)
        sources = make_tree(root)
        problems = []
        jobs = csb.plan_jobs(sources, "tim@host:", problems)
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
            "an excluded symlinked directory gets no separate job",
            not any("Linked dir" in d for d in by_dest),
            list(by_dest),
        )
        case(
            "a link to a socket, or one that is excluded, is nothing to report",
            problems == [],
            problems,
        )
        case(
            "a missing source is reported, not transferred",
            [j for j in jobs if j[2] is None]
            == [(f"{sources[2][0]}: not present", None, None, None)],
        )
        case(
            "local prefix builds absolute destinations",
            csb.plan_jobs(sources, "/b/m/")[0][3] == "/b/m/projects/",
        )


def make_profiles(home: pathlib.Path):
    """A home with a default config dir, two profiles and look-alikes."""
    main = home / ".claude" / "projects"
    (main / "-home-main").mkdir(parents=True)
    (main / "-home-main" / "m.jsonl").write_text("main\n")
    (home / ".claude" / "history.jsonl").write_text("main history\n")
    work = home / ".claude-work"
    (work / "projects" / "-home-shared").mkdir(parents=True)
    (work / "projects" / "-home-shared" / "s.jsonl").write_text("shared\n")
    (work / "projects" / "-home-own").mkdir()
    (work / "projects" / "-home-own" / "o.jsonl").write_text("own\n")
    (work / "history.jsonl").write_text("work history\n")
    (work / "sessions").mkdir()
    (work / "sessions" / "1.json").write_text("{}\n")
    (work / "settings.json").write_text('{"not": "session data"}\n')
    # The usual arrangement: the profile's project linked into the default dir.
    (main / "-home-shared").symlink_to(work / "projects" / "-home-shared")
    # A profile with nothing but a prompt history.
    (home / ".claude-old").mkdir()
    (home / ".claude-old" / "history.jsonl").write_text("old history\n")
    # A profile reached through a symlink keeps the link's name.
    elsewhere = home / "elsewhere" / "cfg"
    (elsewhere / "projects" / "-home-far").mkdir(parents=True)
    (elsewhere / "projects" / "-home-far" / "f.jsonl").write_text("far\n")
    (home / ".claude-linked").symlink_to(elsewhere)
    # Not profiles: scratch space, a plain file, a dangling link.
    (home / ".claude-tmp" / "claude-1000").mkdir(parents=True)
    (home / ".claude-tmp" / "claude-1000" / "x.jsonl").write_text("scratch\n")
    (home / ".claude-notes").write_text("a file\n")
    (home / ".claude-gone").symlink_to(home / "nowhere")
    return [
        (str(main), "projects", []),
        (str(home / ".claude" / "history.jsonl"), "history.jsonl", []),
        *csb.profile_sources(str(home)),
    ]


def test_profiles():
    with tempfile.TemporaryDirectory(dir=HERE) as td:
        home = pathlib.Path(td)
        sources = make_profiles(home)
        got = {name for _src, name, _f in sources if name.startswith("profiles/")}
        case(
            "profiles are found with only the parts they have",
            got
            == {
                "profiles/.claude-work/projects",
                "profiles/.claude-work/history.jsonl",
                "profiles/.claude-work/sessions",
                "profiles/.claude-old/history.jsonl",
                "profiles/.claude-linked/projects",
            },
            sorted(got),
        )
        case(
            "an unreadable home gives no profiles, not an error",
            csb.profile_sources(str(home / "missing")) == [],
        )
        jobs = csb.plan_jobs(sources, "tim@host:")
        by_dest = {}
        for label, extra, src, dest in jobs:
            if dest:
                by_dest.setdefault(dest, []).append((label, extra, src))
        case(
            "a profile's file goes into the profile's directory",
            [j[2] for j in by_dest.get("tim@host:profiles/.claude-work/", [])]
            == [str(home / ".claude-work" / "history.jsonl")],
            by_dest.get("tim@host:profiles/.claude-work/"),
        )
        work = by_dest.get("tim@host:profiles/.claude-work/projects/", [])
        case(
            "a project already sent through ~/.claude/projects is left out",
            len(work) == 1 and work[0][1] == ["--exclude=/-home-shared"],
            work,
        )
        case(
            "a directory is never the source of two jobs",
            len([j[2] for j in jobs if j[2]]) == len({j[2] for j in jobs if j[2]}),
            [j[2] for j in jobs],
        )
        again = csb.plan_jobs([sources[0], sources[0]], "tim@host:")
        case(
            "a source listed twice is sent once",
            [j[2] is None for j in again] == [False, False, True]
            and "already sent" in again[-1][0],
            again,
        )

        if shutil.which("rsync") is None:
            print("skip real rsync profile layout: rsync not installed")
            return
        dest = home / "dest"
        dest.mkdir()
        for round_no in (1, 2):
            for _label, extra, src, dst in csb.plan_jobs(sources, f"{dest}/"):
                if src is None:
                    continue
                r = subprocess.run(
                    [
                        "rsync",
                        *csb.RSYNC_OPTS,
                        *csb.RSYNC_REMOTE_OPTS,
                        *extra,
                        src,
                        dst,
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                case(
                    f"round {round_no}: rsync {dst[len(str(dest)) :]} exits 0",
                    r.returncode == 0,
                    r.stderr,
                )
        prof = dest / "profiles"
        case(
            "profile transcripts land under profiles/<name>/projects",
            (prof / ".claude-work/projects/-home-own/o.jsonl").read_text() == "own\n",
        )
        case(
            "each profile keeps its own prompt history",
            (prof / ".claude-work/history.jsonl").read_text() == "work history\n"
            and (prof / ".claude-old/history.jsonl").read_text() == "old history\n"
            and (dest / "history.jsonl").read_text() == "main history\n",
        )
        case(
            "the shared project is stored once, under projects/",
            (dest / "projects/-home-shared/s.jsonl").read_text() == "shared\n"
            and not (prof / ".claude-work/projects/-home-shared").exists(),
        )
        case(
            "a symlinked profile is copied as a directory under the link's name",
            (prof / ".claude-linked/projects/-home-far/f.jsonl").read_text() == "far\n"
            and not (prof / ".claude-linked").is_symlink(),
        )
        case(
            "profile session registry copied",
            (prof / ".claude-work/sessions/1.json").exists(),
        )
        case(
            "nothing else of a profile is sent",
            sorted(p.name for p in (prof / ".claude-work").iterdir())
            == ["history.jsonl", "projects", "sessions"],
            sorted(p.name for p in (prof / ".claude-work").iterdir()),
        )
        case(
            "look-alikes are not treated as profiles",
            sorted(p.name for p in prof.iterdir())
            == [".claude-linked", ".claude-old", ".claude-work"],
            sorted(p.name for p in prof.iterdir()),
        )
    case(
        "the real SOURCES include the session registry",
        ("~/.claude/sessions", "sessions", []) in csb.SOURCES,
    )


def test_cannot_start_and_lock():
    with tempfile.TemporaryDirectory(dir=HERE) as td:
        real_state, real_which = csb.STATE_DIR, csb.shutil.which
        csb.STATE_DIR = pathlib.Path(td) / "state"
        csb.shutil.which = lambda _name: None
        log = io.StringIO()
        try:
            with contextlib.redirect_stderr(log):
                code = call_run()
        finally:
            csb.shutil.which = real_which
        case(
            "a run that cannot start exits 2 and says why",
            code == 2 and "rsync not installed" in log.getvalue(),
            (code, log.getvalue()),
        )
        case(
            "a run that cannot start is recorded as a failure",
            (csb.STATE_DIR / "failing-since").exists()
            and not (csb.STATE_DIR / "last-success").exists(),
        )
        try:
            first = csb.acquire_lock()
            second = csb.acquire_lock()
            case("the lock is taken once", first is not None and second is None)
            first.close()
            third = csb.acquire_lock()
            case("the lock is free again after the holder closes it", third is not None)
            if third is not None:
                third.close()
        finally:
            csb.STATE_DIR = real_state


def test_symlinks():
    """What is followed, what is refused, and what is reported as not backed up."""
    with tempfile.TemporaryDirectory(dir=HERE) as td:
        root = pathlib.Path(td)
        src = root / "cfg" / "projects"
        (src / "-proj" / "sub").mkdir(parents=True)
        (src / "-proj" / "a.jsonl").write_text("a\n")
        (src / "-other" / "memory").mkdir(parents=True)
        (src / "-other" / "memory" / "m.md").write_text("m\n")
        outside = root / "outside"
        (outside / "notes").mkdir(parents=True)
        (outside / "notes" / "n.md").write_text("n\n")
        (outside / "shared.jsonl").write_text("shared\n")
        (outside / "history.jsonl").write_text("real history\n")
        (outside / "elsewhere.jsonl").write_text("renamed\n")
        # In-tree relative link: kept as a link. Out-of-tree: left out, reported.
        (src / "-proj" / "memory").symlink_to("../-other/memory")
        (src / "-proj" / "sub" / "notes").symlink_to(outside / "notes")
        (src / "-proj" / "shared.jsonl").symlink_to(outside / "shared.jsonl")
        (src / "-proj" / "dangling").symlink_to(root / "nowhere")
        # A top-level link to an ancestor of the source must never be followed.
        (src / "-everything").symlink_to(root)
        (root / "cfg" / "history.jsonl").symlink_to(outside / "history.jsonl")
        (root / "cfg" / "tasks").symlink_to(outside / "elsewhere.jsonl")
        sources = [
            (str(src), "projects", []),
            (str(root / "cfg" / "history.jsonl"), "history.jsonl", []),
            (str(root / "cfg" / "tasks"), "tasks", []),
        ]
        problems = []
        jobs = csb.plan_jobs(sources, f"{root}/dest/", problems)
        case(
            "a link to something containing the source is refused and reported",
            not any(j[2] == f"{root}/" for j in jobs)
            and "--exclude=/-everything" in jobs[0][1]
            and any("-everything is a symlink" in p for p in problems),
            (jobs[0][1], problems),
        )
        case(
            "a symlinked file source is sent from the file it points to",
            any(j[2] == str(outside / "history.jsonl") for j in jobs),
            [j[2] for j in jobs],
        )
        case(
            "a symlinked file source with another name is reported, not sent",
            any("cfg/tasks is a symlink" in p for p in problems)
            and not any(j[2] and j[2].endswith("elsewhere.jsonl") for j in jobs),
            problems,
        )
        case(
            "links leading out of what is sent are reported",
            any("sub/notes is a symlink" in p for p in problems)
            and any("-proj/shared.jsonl is a symlink" in p for p in problems),
            problems,
        )
        case(
            "in-tree and dangling links are not reported",
            not any("-proj/memory" in p or "dangling" in p for p in problems),
            problems,
        )
        both = csb.plan_jobs(
            [*sources, (str(outside / "notes"), "notes", [])],
            f"{root}/dest/",
            again := [],
        )
        case(
            "a link to something another job sends is not reported",
            both and not any("sub/notes" in p for p in again),
            again,
        )
        many = root / "many"
        many.mkdir()
        for i in range(csb.MAX_LINK_WARNINGS + 3):
            (many / f"l{i}").symlink_to(outside / "shared.jsonl")
        csb.plan_jobs([(str(many), "many", [])], f"{root}/dest/", capped := [])
        case(
            "a flood of such links is counted, not listed",
            len(capped) == csb.MAX_LINK_WARNINGS + 1 and "3 more" in capped[-1],
            capped,
        )
        if shutil.which("rsync") is None:
            print("skip real rsync symlink check: rsync not installed")
            return
        dest = root / "dest"
        dest.mkdir()
        codes = [
            subprocess.run(
                ["rsync", *csb.RSYNC_OPTS, *extra, s, d],
                capture_output=True,
                check=False,
            ).returncode
            for _l, extra, s, d in jobs
            if s
        ]
        proj = dest / "projects" / "-proj"
        case("the transfers succeed", set(codes) == {0}, codes)
        case(
            "the in-tree link is stored as a link",
            (proj / "memory").is_symlink() and (proj / "memory" / "m.md").exists(),
        )
        stored = [
            str(p.relative_to(dest))
            for p in dest.rglob("*")
            if p.is_symlink() and p != proj / "memory"
        ]
        case("no link out of the tree reaches the destination", not stored, stored)
        case(
            "the symlinked history arrives as a file",
            (dest / "history.jsonl").read_text() == "real history\n"
            and not (dest / "history.jsonl").is_symlink(),
        )


FAKE_SSH = """#!/usr/bin/env python3
# Stand-in for ssh + sshd + authorized_keys' forced command: rsync runs
#   <rsh> -l user host rsync --server ...
# and the server side sees that remote command in SSH_ORIGINAL_COMMAND.
import os, sys
args = sys.argv[1:]
os.environ["SSH_ORIGINAL_COMMAND"] = " ".join(args[args.index("rsync"):])
os.execv({rrsync!r}, [{rrsync!r}, "-wo", "-no-del", {dest!r}])
"""


def test_through_rrsync():
    """The planned jobs, pushed through the server's real rrsync restriction."""
    rrsync = shutil.which("rrsync")
    if shutil.which("rsync") is None or rrsync is None:
        print("skip rrsync cases: rsync or rrsync not installed")
        return
    with tempfile.TemporaryDirectory(dir=HERE) as td:
        home = pathlib.Path(td)
        sources = make_profiles(home)
        (home / ".claude-with space" / "projects" / "-p").mkdir(parents=True)
        (home / ".claude-with space" / "projects" / "-p" / "x.jsonl").write_text("sp\n")
        (home / ".claude-with space" / "history.jsonl").write_text("space history\n")
        sources = [*sources[:2], *csb.profile_sources(str(home))]
        dest = home / "server"
        dest.mkdir()
        ssh = home / "fake-ssh"
        ssh.write_text(FAKE_SSH.format(rrsync=rrsync, dest=str(dest)))
        ssh.chmod(0o755)
        failed = []
        for round_no in (1, 2):
            (home / ".claude" / "history.jsonl").write_text("main history\n" * round_no)
            for label, extra, src, dst in csb.plan_jobs(sources, "tim@host:"):
                if src is None:
                    continue
                r = subprocess.run(
                    ["rsync", *csb.RSYNC_OPTS, *csb.RSYNC_REMOTE_OPTS, "-e", str(ssh)]
                    + [*extra, src, dst],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if r.returncode != 0:
                    failed.append((round_no, label, r.returncode, r.stderr[-300:]))
        case("every job is accepted by rrsync, twice over", not failed, failed)
        case(
            "an existing file is updated in place through rrsync",
            (dest / "history.jsonl").read_text() == "main history\n" * 2,
        )
        case(
            "nested profile destinations are created through rrsync",
            (dest / "profiles/.claude-work/history.jsonl").read_text()
            == "work history\n"
            and (dest / "profiles/.claude-work/projects/-home-own/o.jsonl").exists()
            and (dest / "profiles/.claude-linked/projects/-home-far/f.jsonl").exists(),
        )
        case(
            "a profile name with a space survives the remote command line",
            (dest / "profiles/.claude-with space/projects/-p/x.jsonl").read_text()
            == "sp\n"
            and (dest / "profiles/.claude-with space/history.jsonl").exists(),
        )
        case(
            "the linked project is a directory on the server",
            (dest / "projects/-home-shared/s.jsonl").exists()
            and not (dest / "projects/-home-shared").is_symlink(),
        )


def test_run():
    """run() as on big-storage (the local-copy branch), start to finish, in-process."""
    if shutil.which("rsync") is None:
        print("skip run cases: rsync not installed")
        return
    saved = (
        csb.STATE_DIR,
        csb.BACKUP_ROOT,
        csb.SOURCES,
        csb.profile_sources,
        csb.socket.gethostname,
        csb.os.path.ismount,
        csb.run_rsync,
        csb.plan_jobs,
        csb.LAST_SOURCES,
    )
    with tempfile.TemporaryDirectory(dir=HERE) as td:
        home = pathlib.Path(td)
        sources = make_profiles(home)
        (home / "backups").mkdir()
        csb.STATE_DIR = home / "state"
        csb.BACKUP_ROOT = home / "backups"
        csb.SOURCES = sources[:2]
        csb.profile_sources = lambda _home: sources[2:]
        # In-process, "~" is the real home: never the real ~/.config/Claude.
        csb.LAST_SOURCES = []
        csb.socket.gethostname = lambda: "big-storage"
        csb.os.path.ismount = lambda _p: True
        dest = home / "backups" / "big-storage.welland.mithis.com" / "claude-sessions"
        marker = dest / ".last-backup"

        def go():
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = call_run()
            return code, out.getvalue(), err.getvalue()

        try:
            code, out, err = go()
            case(
                "a clean run exits 0 and stamps the destination and the state",
                code == 0
                and csb.parse_stamp(marker.read_text()) is not None
                and (csb.STATE_DIR / "last-success").exists()
                and (csb.STATE_DIR / "warning").read_text() == "",
                (code, out, err),
            )
            case(
                "a clean run copied the default dir and the profiles",
                (dest / "projects/-home-main/m.jsonl").exists()
                and (
                    dest / "profiles/.claude-work/projects/-home-own/o.jsonl"
                ).exists(),
            )
            marker.write_text("2026-01-01T00:00:00Z\n")
            real_run = csb.run_rsync
            calls = []

            def one_bad(label, args):
                calls.append(label)
                if len(calls) == 2:
                    return subprocess.CompletedProcess(args, 23, "", "some files\n")
                return real_run(label, args)

            csb.run_rsync = one_bad
            code, out, err = go()
            case(
                "one failed job fails the run but the others still go",
                code == 1 and len(calls) > 2 and "with 1 failure(s)" in out,
                (code, len(calls), out),
            )
            case(
                "a failed run leaves the marker alone and starts failing-since",
                marker.read_text() == "2026-01-01T00:00:00Z\n"
                and (csb.STATE_DIR / "failing-since").exists(),
            )
            calls.clear()

            def down(label, args):
                calls.append(label)
                return subprocess.CompletedProcess(args, 255, "", "No route to host\n")

            csb.run_rsync = down
            code, out, err = go()
            jobs = len([j for j in saved[7](csb.SOURCES + sources[2:], "x/") if j[2]])
            case(
                "an unreachable server ends the run after the first job",
                code == 1
                and len(calls) == 1
                and f"with {jobs} failure(s)" in out
                and "remaining job(s) not attempted" in err,
                (code, len(calls), jobs, out, err),
            )
            csb.run_rsync = real_run
            code, out, err = go()
            case(
                "the next clean run clears failing-since",
                code == 0 and not (csb.STATE_DIR / "failing-since").exists(),
                (code, err),
            )

            def boom(*_a, **_k):
                raise RuntimeError("unexpected")

            csb.plan_jobs = boom
            code, out, err = go()
            case(
                "an unexpected error is a recorded failed run, with its traceback",
                code == 3
                and "RuntimeError: unexpected" in err
                and (csb.STATE_DIR / "failing-since").exists(),
                (code, err),
            )
            csb.plan_jobs = saved[7]
            csb.SOURCES = [(str(home / "missing"), "projects", [])]
            csb.profile_sources = lambda _home: []
            (csb.STATE_DIR / "failing-since").unlink()
            code, out, err = go()
            case(
                "a run with nothing to send is a failure, not a success",
                code == 2
                and "nothing to back up" in err
                and (csb.STATE_DIR / "failing-since").exists(),
                (code, err),
            )
            csb.os.path.ismount = lambda _p: False
            code, out, err = go()
            case(
                "an unmounted /backups refuses to run",
                code == 2 and "not mounted" in err,
                (code, err),
            )
        finally:
            (
                csb.STATE_DIR,
                csb.BACKUP_ROOT,
                csb.SOURCES,
                csb.profile_sources,
                csb.socket.gethostname,
                csb.os.path.ismount,
                csb.run_rsync,
                csb.plan_jobs,
                csb.LAST_SOURCES,
            ) = saved


def test_shell_include():
    """The shell-start warning, including the cases no run is alive to report."""
    include = os.path.join(HERE, "..", "bash", "include", "claude-sessions-backup")
    if shutil.which("bash") is None or not os.path.exists(include):
        print("skip shell include cases: bash or the include is missing")
        return
    with tempfile.TemporaryDirectory(dir=HERE) as td:
        state = pathlib.Path(td) / "claude-sessions-backup"

        def shown():
            # `set -i` cannot be done after start-up; the include only reads $-.
            r = subprocess.run(
                ["bash", "--norc", "--noprofile", "-i", "-c", f'source "{include}"'],
                env={**os.environ, "XDG_STATE_HOME": td},
                capture_output=True,
                text=True,
                check=False,
                stdin=subprocess.DEVNULL,
            )
            return "\n".join(
                ln for ln in r.stderr.splitlines() if "claude-sessions-backup:" in ln
            )

        case("no state directory, no output", shown() == "", shown())
        state.mkdir()
        (state / "warning").write_text("")
        (state / "last-success").write_text("2026-11-22T00:00:00Z\n")
        case("fresh state, no output", shown() == "", shown())
        old = time.time() - 3 * 86400
        os.utime(state / "last-success", (old, old))
        got = shown()
        case(
            "a last-success nobody refreshes is reported by the shell itself",
            "has not completed a backup since" in got,
            got,
        )
        (state / "warning").write_text(
            "claude-sessions-backup: this machine last succeeded 2026-11-19 00:00Z\n"
            "claude-sessions-backup: other.example: stale\n"
        )
        got = shown()
        case(
            "the script's own warning is printed, without a second one from the shell",
            "last succeeded" in got
            and "other.example" in got
            and "has not completed" not in got,
            got,
        )
        (state / "last-success").unlink()
        (state / "warning").write_text("")
        (state / "failing-since").write_text("2026-11-19T00:00:00Z\n")
        os.utime(state / "failing-since", (old, old))
        case(
            "without any success the first failure's age is used",
            "has not completed a backup since" in shown(),
            shown(),
        )


def test_escape():
    case(
        "filter metacharacters are escaped",
        csb.rsync_escape("a[b]*?\\") == "a\\[b]\\*\\?\\\\",
    )
    case(
        "a backslash alone is left as it is",
        csb.rsync_escape("back\\slash") == "back\\slash",
        csb.rsync_escape("back\\slash"),
    )
    if shutil.which("rsync") is None:
        print("skip real rsync escape check: rsync not installed")
        return
    # The escape only matters for the exclude of a linked entry: a pattern that
    # fails to match lets rsync copy the link itself as well.
    with tempfile.TemporaryDirectory(dir=HERE) as td:
        root = pathlib.Path(td)
        names = ["odd[name]", "star*name", "what?name", "back\\slash", "mix[\\]x"]
        (root / "src").mkdir()
        for n in names:
            (root / "targets" / n).mkdir(parents=True)
            (root / "targets" / n / "f.jsonl").write_text(n)
            (root / "src" / n).symlink_to(root / "targets" / n)
        dest = root / "dest"
        dest.mkdir()
        codes = [
            subprocess.run(
                ["rsync", *csb.RSYNC_OPTS, *extra, src, dst],
                capture_output=True,
                check=False,
            ).returncode
            for _l, extra, src, dst in csb.plan_jobs(
                [(str(root / "src"), "projects", [])], f"{dest}/"
            )
        ]
        bad = [
            n
            for n in names
            if (dest / "projects" / n).is_symlink()
            or not (dest / "projects" / n / "f.jsonl").exists()
        ]
        case(
            "linked entries with pattern characters arrive as directories",
            set(codes) == {0} and not bad,
            (codes, bad),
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
        filt = dest / "filtered"
        case(
            "a top-level exclude leaves the entry out",
            not (filt / "Cache").exists(),
        )
        case(
            "an excluded name below the top level is kept",
            (filt / "sub/Cache/keep").exists(),
        )
        case(
            "an excluded symlinked directory is not sent",
            not (filt / "Linked dir").exists()
            and not (filt / "Linked dir").is_symlink(),
        )


def test_config():
    case(
        "the sources are exactly what must be backed up, unfiltered, Desktop last",
        [*csb.SOURCES, *csb.LAST_SOURCES]
        == [
            ("~/.claude/projects", "projects", []),
            ("~/.claude/history.jsonl", "history.jsonl", []),
            ("~/.claude/todos", "todos", []),
            ("~/.claude/tasks", "tasks", []),
            ("~/.claude/sessions", "sessions", []),
            ("~/.claude/file-history", "file-history", []),
            ("~/.claude/jobs", "jobs", []),
            ("~/.config/superpowers/conversation-archive", "conversation-archive", []),
            ("~/.config/Claude", "claude-desktop", []),
        ]
        and csb.LAST_SOURCES == [("~/.config/Claude", "claude-desktop", [])],
    )
    case(
        "RSYNC_OPTS has nothing that deletes or truncates, and filters only unsafe links",
        csb.RSYNC_OPTS
        == [
            "-a",
            "--sparse",
            "--partial-dir=.rsync-partial",
            "--mkpath",
            "--safe-links",
            "--timeout=900",
            "--stats",
        ],
    )
    case("transfers over ssh are compressed", csb.RSYNC_REMOTE_OPTS == ["-z"])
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

# A stand-in ssh for close_master(): no master socket was ever made.
FAKE_SSH_CLIENT = """#!/usr/bin/env python3
import sys
sys.stderr.write("Control socket connect(x): No such file or directory\\n")
sys.exit(255)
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
        (home / "bin/ssh").write_text(FAKE_SSH_CLIENT)
        (home / "bin/ssh").chmod(0o755)
        (home / ".claude-work/projects").mkdir(parents=True)
        (home / ".claude-work/history.jsonl").write_text("x")
        for src, _name, _filters in [*csb.SOURCES, *csb.LAST_SOURCES]:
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
        ssh = csb.SSH.replace(str(csb.KEY), key).replace(
            str(csb.STATE_DIR), f"{home}/state/claude-sessions-backup"
        )
        opts += ["-z", "-e", ssh]
        dst = f"tim@{csb.BACKUP_HOST}:"
    h = f"{home}/"
    work = f"{h}.claude-work/"
    return [
        [*opts, "--exclude=/linked", f"{h}.claude/projects/", f"{dst}projects/"],
        [*opts, f"{h}elsewhere/", f"{dst}projects/linked/"],
        [*opts, f"{h}.claude/history.jsonl", f"{dst}./"],
        [*opts, f"{h}.claude/todos/", f"{dst}todos/"],
        [*opts, f"{h}.claude/tasks/", f"{dst}tasks/"],
        [*opts, f"{h}.claude/sessions/", f"{dst}sessions/"],
        [*opts, f"{h}.claude/file-history/", f"{dst}file-history/"],
        [*opts, f"{h}.claude/jobs/", f"{dst}jobs/"],
        [
            *opts,
            f"{h}.config/superpowers/conversation-archive/",
            f"{dst}conversation-archive/",
        ],
        [*opts, f"{work}projects/", f"{dst}profiles/.claude-work/projects/"],
        [*opts, f"{work}history.jsonl", f"{dst}profiles/.claude-work/"],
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


def test_run_rsync():
    """Connection blips are retried after RETRY_DELAYS; everything else is not."""
    real_run, real_sleep = csb.subprocess.run, csb.time.sleep
    calls, sleeps = [], []

    def scenario(results):
        queue = list(results)

        def fake_run(args, **_kwargs):
            calls.append(args)
            code, err = queue.pop(0)
            return subprocess.CompletedProcess(args, code, stdout="", stderr=err)

        calls.clear()
        sleeps.clear()
        csb.subprocess.run = fake_run
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            r = csb.run_rsync("job", ["rsync", "src", "dst"])
        return r.returncode, len(calls), log.getvalue()

    csb.time.sleep = sleeps.append
    try:
        dns = "ssh: Could not resolve hostname big-storage: Name or service not known\n"
        got = scenario([(255, dns), (0, "")])
        case(
            "a resolver blip is retried and then succeeds",
            got[:2] == (0, 2) and sleeps == [csb.RETRY_DELAYS[0]],
            (got[:2], sleeps),
        )
        case(
            "the retry is logged with the reason",
            "retry job: rsync exit 255, again in" in got[2] and dns.strip() in got[2],
            got[2],
        )
        down = "ssh: connect to host big-storage port 22: No route to host\n"
        got = scenario([(255, down)] * 5)
        case(
            "retries stop after RETRY_DELAYS",
            got[:2] == (255, len(csb.RETRY_DELAYS) + 1)
            and sleeps == list(csb.RETRY_DELAYS),
            (got[:2], sleeps),
        )
        got = scenario([(12, "rsync: connection unexpectedly closed\n"), (0, "")])
        case("a broken stream is retried", got[:2] == (0, 2), got[:2])
        refused = "tim@big-storage: Permission denied (publickey,password).\n"
        got = scenario([(255, refused), (0, "")])
        case(
            "an authentication refusal is not retried",
            got[:2] == (255, 1) and sleeps == [],
            (got[:2], sleeps),
        )
        got = scenario(
            [(23, "rsync: some files/attrs were not transferred\n"), (0, "")]
        )
        case("a file error is not retried", got[:2] == (23, 1), got[:2])
        refusal = "/usr/bin/rrsync error: unsafe arg: projects/x\nrsync: connection unexpectedly closed\n"
        got = scenario([(12, refusal), (0, "")])
        case("an rrsync refusal is not retried", got[:2] == (12, 1), got[:2])
        hostkey = "Host key verification failed.\r\n"
        got = scenario([(255, hostkey), (0, "")])
        case("a host key failure is not retried", got[:2] == (255, 1), got[:2])
        busy = "/usr/bin/rrsync error: Another instance of rrsync is already accessing this directory.\n"
        got = scenario([(12, busy), (0, "")])
        case("a busy rrsync is waited for", got[:2] == (0, 2), got[:2])
        got = scenario([(24, "")])
        case("vanished source files are a success", got[:2] == (24, 1), got[:2])
    finally:
        csb.subprocess.run, csb.time.sleep = real_run, real_sleep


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
        old = datetime.datetime(2026, 10, 1, tzinfo=UTC).timestamp()
        for name in ("never.example", "new.example", "retired.example"):
            (root / name / "claude-sessions").mkdir(parents=True)
        os.utime(root / "never.example" / "claude-sessions", (old, old))
        new = (now - datetime.timedelta(hours=1)).timestamp()
        os.utime(root / "new.example" / "claude-sessions", (new, new))
        (root / "retired.example" / "claude-sessions" / ".last-backup").write_text(
            "2026-01-01T00:00:00Z\n"
        )
        (root / "retired.example" / "claude-sessions" / ".retired").write_text("")
        (root / "binary.example" / "claude-sessions").mkdir(parents=True)
        (root / "binary.example" / "claude-sessions" / ".last-backup").write_bytes(
            b"\xff\xfe\x00garbage"
        )
        got = csb.stale_machines(root, now, skip="self.example")
        case(
            "a machine that never completed a backup is reported once it is old",
            any(w.startswith("never.example: no completed backup") for w in got)
            and not any("new.example" in w for w in got),
            got,
        )
        case("a retired machine is silent", not any("retired" in w for w in got), got)
        case(
            "a marker that is not text is reported, not raised",
            any(w.startswith("binary.example: unreadable") for w in got),
            got,
        )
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
        case(
            "machines without a backup dir are ignored",
            len(got) == 4 and not any("no-backup" in w for w in got),
            got,
        )


def test_update_state():
    real_state = csb.STATE_DIR
    with tempfile.TemporaryDirectory(dir=HERE) as td:
        csb.STATE_DIR = pathlib.Path(td) / "state"
        try:
            _update_state_cases()
        finally:
            csb.STATE_DIR = real_state


def _update_state_cases():
    if True:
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
        # A full disk leaves an empty last-success: its mtime has to stand in.
        last = csb.STATE_DIR / "last-success"
        last.write_text("")
        old = (t0 - 10 * day).timestamp()
        os.utime(last, (old, old))
        got = csb.update_state(False, t0 + 9 * day, [])
        case(
            "an empty last-success still ages into a warning",
            len(got) == 1 and "last succeeded 2026-10-22" in got[0],
            got,
        )
        case(
            "state files are replaced whole, with no temporary left behind",
            sorted(p.name for p in csb.STATE_DIR.iterdir())
            == ["failing-since", "last-success", "warning"],
            sorted(p.name for p in csb.STATE_DIR.iterdir()),
        )


if __name__ == "__main__":
    test_plan_shapes()
    test_profiles()
    test_symlinks()
    test_through_rrsync()
    test_run()
    test_shell_include()
    test_cannot_start_and_lock()
    test_escape()
    test_real_rsync_layout()
    test_run_rsync()
    test_config()
    test_main_outcomes()
    test_stale_machines()
    test_update_state()
    if FAILED:
        print(f"\n{len(FAILED)} case(s) failed")
        sys.exit(1)
    print("\nall cases passed")
