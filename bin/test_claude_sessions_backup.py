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
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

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
    # A Claude Desktop config dir with state worth keeping and state that is
    # cache or credentials (names as found in ~/.config/Claude).
    desktop = root / "desktop"
    for d in ("claude-code-sessions/acct/org", "Code Cache/js", "claude-code/2.1.325"):
        (desktop / d).mkdir(parents=True)
    (desktop / "claude-code-sessions/acct/org/local_1.json").write_text("{}\n")
    (desktop / "claude_desktop_config.json").write_text("{}\n")
    (desktop / "Code Cache/js/x").write_text("cache\n")
    (desktop / "claude-code/2.1.325/claude").write_text("binary\n")
    (desktop / "config.json").write_text('{"oauth:tokenCache": "secret"}\n')
    (desktop / "Cookies").write_text("cookies\n")
    (desktop / "Cookies-journal").write_text("")
    # Excluded names deeper down must be kept: the excludes are top-level only.
    (desktop / "scratch-workspaces/Cache").mkdir(parents=True)
    (desktop / "scratch-workspaces/Cache/keep").write_text("user file\n")
    (desktop / "scratch-workspaces/config.json").write_text("{}\n")
    # An excluded entry that is a symlink to a directory elsewhere must not be
    # followed by plan_jobs' separate linked-directory job.
    elsewhere = root / "elsewhere-local-storage"
    elsewhere.mkdir()
    (elsewhere / "leveldb").write_text("session token\n")
    (desktop / "Local Storage").symlink_to(elsewhere)
    # Take the desktop filters from the real SOURCES so a broken wiring there
    # is caught; only the path is swapped for the test tree.
    filters = next(f for _s, n, f in csb.SOURCES if n == "claude-desktop")
    return [
        (str(projects), "projects", []),
        (str(root / "claude" / "history.jsonl"), "history.jsonl", []),
        (str(root / "claude" / "todos"), "todos", []),
        (str(desktop), "claude-desktop", filters),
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
            "an excluded symlinked directory gets no separate job",
            not any("Local Storage" in d for d in by_dest),
            list(by_dest),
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
                code = csb.main()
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
        first = csb.acquire_lock()
        second = csb.acquire_lock()
        case("the lock is taken once", first is not None and second is None)
        first.close()
        third = csb.acquire_lock()
        case("the lock is free again after the holder closes it", third is not None)
        if third is not None:
            third.close()
        csb.STATE_DIR = real_state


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
        case(
            "desktop session index copied",
            (desk / "claude-code-sessions/acct/org/local_1.json").exists(),
        )
        case(
            "desktop config copied",
            (desk / "claude_desktop_config.json").exists(),
        )
        left_out = [
            n
            for n in (
                "Code Cache",
                "claude-code",
                "config.json",
                "Cookies",
                "Cookies-journal",
                "Local Storage",
            )
            if (desk / n).exists() or (desk / n).is_symlink()
        ]
        case(
            "desktop caches, binaries and credentials left out", not left_out, left_out
        )
        case(
            "excluded names below the top level are kept",
            (desk / "scratch-workspaces/Cache/keep").exists()
            and (desk / "scratch-workspaces/config.json").exists(),
        )

    case(
        "the real SOURCES include Claude Desktop with its excludes",
        any(
            name == "claude-desktop" and "--exclude=/config.json" in filters
            for _src, name, filters in csb.SOURCES
        ),
    )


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
    test_profiles()
    test_cannot_start_and_lock()
    test_escape()
    test_real_rsync_layout()
    test_run_rsync()
    test_stale_machines()
    test_update_state()
    if FAILED:
        print(f"\n{len(FAILED)} case(s) failed")
        sys.exit(1)
    print("\nall cases passed")
