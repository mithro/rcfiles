#!/usr/bin/env python3
"""Back up this machine's Claude Code session storage to big-storage.

Copies, without ever deleting on the destination:
  ~/.claude/projects/                       transcripts + per-project memory
  ~/.claude/history.jsonl                   prompt history
  ~/.claude/todos/, tasks/                  per-session todo / task state
  ~/.claude/sessions/                       live pid -> session id registry
  ~/.claude/file-history/                   rewind checkpoints of edited files
  ~/.claude/jobs/                           background job records
  ~/.config/superpowers/conversation-archive/   episodic-memory plugin archive
  ~/.config/Claude/                         Claude Desktop state (see below)
  ~/.claude-*/                              other profiles (see below)

Destination: /backups/machines/<this-machine>/claude-sessions/ on
big-storage.welland.mithis.com, holding projects/, history.jsonl, todos/,
tasks/, sessions/, file-history/, jobs/, conversation-archive/,
claude-desktop/, profiles/ and .last-backup directly. On big-storage itself
this is a local copy; everywhere else it is rsync over ssh using the dedicated
key ~/.ssh/keys/claude-sessions-backup, which big-storage's authorized_keys
pins with rrsync to that one directory (so a leaked key cannot read any backup
or reach another machine's). Run hourly by claude-sessions-backup.timer.

Claude Desktop: the transcripts of its Code sessions are ordinary Claude Code
sessions and already land in ~/.claude/projects. ~/.config/Claude holds what
the app adds on top: the session index (claude-code-sessions/: titles, cwd,
cliSessionId, starred/archived), Cowork state (local-agent-mode-sessions/),
scratch workspaces, git-shadow refs, claude_desktop_config.json (MCP servers,
preferences) and logs. Nothing in it is excluded: login state (config.json's
oauth:tokenCache, Cookies, ...), caches, VM images and bundled binaries are all
sent, because backing up too much is preferred to missing something. Its
symlinks are treated like any other source's (see "Symlinks" below).

The copies hold login tokens, and modes are preserved, so privacy on the server
relies on each claude-sessions directory being 0700. Cookies may be encrypted
with a login-keyring key, which is not backed up.

Other profiles: Claude Code run with CLAUDE_CONFIG_DIR=~/.claude-<name> (a
second account, an isolated experiment, an old config dir kept aside) keeps
its own projects/, history.jsonl and so on there. Every directory matching
~/.claude-* that has a projects/ or a history.jsonl is a profile and is sent
to profiles/<directory name>/, with the same names inside as ~/.claude gets
at the top level. (Until 2026-11-22 a profile's transcripts were only backed
up where something had symlinked its project directories into
~/.claude/projects, and its prompt history never was.)

Nothing is sent twice: a directory that an earlier source already sent (a
profile's project that is symlinked into ~/.claude/projects is the usual case)
is left out of the later one. To restore a profile, take
profiles/<name>/projects/ plus the projects/ entries that ~/.claude/projects
links into it.

Symlinks: a top-level directory symlink of a source is followed (sent from
where it points). Any other symlink is copied as a link if it stays inside the
directory being sent and is otherwise left out (--safe-links), because a link
stored on the server in place of a directory makes rrsync refuse that name
from then on. A link that is left out and that points at a file or directory
no job of this run sends is named in the warning file: its data is not in the
backup.

Why no --delete: Claude Code's cleanupPeriodDays sweep deletes local
transcripts; the whole point of this backup is that those deletions do NOT
propagate. Only one version of each file is kept, though. Transcripts are
append-only, so that is enough for them; Desktop's databases, config and VM
images are rewritten in place, may be caught mid-write, and a bad local copy
replaces the good one on the next run.

Restoring Desktop databases: because nothing is deleted, a -journal, -wal or
-shm file the app has since removed can still be present and corrupt the newer
database beside it. Work on a copy and compare timestamps before opening it.

Staleness: every run, including one that fails or gets SIGTERM, rewrites
~/.local/state/claude-sessions-backup/warning,
which bash/include/claude-sessions-backup prints at shell start. It is empty
while backups are fresh; it names this machine when its last full success is
older than STALE_AFTER, and on big-storage it also names every other machine
whose .last-backup is that old. (From 2026-09-30 to 2026-11-18 every machine
failed hourly and only the journal knew.) A run that cannot start (no rsync,
no key, /backups not mounted, nothing to send) or that dies on an unexpected
error counts as a failed run for this. A run that never gets as far as
writing the file (SIGKILL, hung, timer disabled, lock held by a stuck run) is
caught by the shell include itself, which looks at the age of last-success.

Transient failures: a job whose rsync exits with a connection-level code
(RETRY_ON) is tried again after each delay in RETRY_DELAYS, so a cross-site
tunnel or resolver blip of a minute or two costs nothing. Once one job has
used up its retries on such a failure the server is taken to be unreachable
and the rest of the run is not attempted: dozens of jobs each sleeping through
their own retries would keep a doomed run going for an hour or more, with the
next run waiting behind it.

Only one run at a time: a run started while another holds the lock (a manual
run during the hourly one) exits at once without touching the state.
"""

import datetime
import fcntl
import fnmatch
import os
import pathlib
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import traceback

BACKUP_HOST = "big-storage.welland.mithis.com"
BACKUP_ROOT = pathlib.Path("/backups/machines")
KEY = pathlib.Path.home() / ".ssh" / "keys" / "claude-sessions-backup"
STATE_DIR = (
    pathlib.Path(
        os.environ.get("XDG_STATE_HOME") or pathlib.Path.home() / ".local" / "state"
    )
    / "claude-sessions-backup"
)
STALE_AFTER = datetime.timedelta(hours=48)

# Machines whose kernel hostname is not the name used under /backups/machines.
LABELS = {
    "x1c-work": "x1c-work.welland.mithis.com",
    "desktop": "desktop.buddy.mithis.com",
    "big-storage": "big-storage.welland.mithis.com",
    "tim-yoga": "tim-yoga.welland.mithis.com",
}

# What is taken from a Claude Code config directory, ~/.claude or a profile.
# todos/ is what older versions wrote and tasks/ what current ones do; a part
# a machine does not have is skipped.
CONFIG_PARTS = (
    "projects",
    "history.jsonl",
    "todos",
    "tasks",
    "sessions",
    "file-history",
    "jobs",
)

# (source, path under claude-sessions/, extra rsync filter options). Whether a
# source is a directory or a file is decided when it is looked at; see
# plan_jobs() for how each is sent. Filters are for excluding top-level
# entries (--exclude=/name); no source has one, by choice: an exclude that
# turns out to have covered something valuable is found only when it is needed.
# The order matters: a directory reachable from two sources goes to the first.
# main() sends SOURCES, then the other profiles (profile_sources()), then
# LAST_SOURCES.
SOURCES = [
    *((f"~/.claude/{part}", part, []) for part in CONFIG_PARTS),
    ("~/.config/superpowers/conversation-archive", "conversation-archive", []),
]
# Desktop stays last, after the profiles too: it is by far the largest, and
# transcripts matter more.
LAST_SOURCES = [
    ("~/.config/Claude", "claude-desktop", []),
]

# What a profile directory (~/.claude-<name>) is recognised by.
PROFILE_GLOB = ".claude-*"
PROFILE_MARKERS = ("projects", "history.jsonl")

# No name-based excludes (there used to be *.tmp and *.lock): they applied at
# every depth and silently dropped a uv.lock or Cargo.lock in a scratch
# workspace. A temporary file that vanishes mid-run is exit 24, which is fine.
# --partial-dir rather than --partial: on an interrupted run, --partial
# replaces the complete copy on the server with the truncated new one. Not
# --inplace, for the same reason. An interrupted file may start again from the
# beginning. --sparse: VM images are mostly holes (RSYNC_REMOTE_OPTS is what
# keeps the holes off the wire). Entries named exactly .rsync-partial are not
# sent.
RSYNC_OPTS = [
    "-a",
    "--sparse",
    "--partial-dir=.rsync-partial",
    # Create missing parents of a nested destination (profiles/<name>/...).
    "--mkpath",
    # Leave out symlinks that point outside the directory being sent; see
    # "Symlinks" in the module docstring.
    "--safe-links",
    "--timeout=900",
    "--stats",
]
# 24 = "some source files vanished": normal while sessions are being written.
RSYNC_OK = (0, 24)
# Added for transfers over ssh only: compression. Transcripts are JSON text and
# compress several-fold, desktop reaches big-storage over a ~1 MB/s cross-site
# link (2026-11-22: 100 MB took most of two minutes), and without it the holes
# in Desktop's VM images cross the wire as zeros.
RSYNC_REMOTE_OPTS = ["-z"]
# Exit codes of a transfer that never got going, as opposed to one that ran and
# hit a file problem: ssh could not resolve, connect or authenticate (255), the
# stream broke (12) or an I/O timeout hit (30). Between the sites these are what
# a WireGuard or resolver blip looks like (2026-11-20 on ten64.monarto: one run
# lost to "Could not resolve hostname" during an eth9 carrier flap, the next
# hour fine), so the job is run again after each delay in RETRY_DELAYS.
RETRY_ON = (12, 30, 255)
RETRY_DELAYS = (30, 90)
# Failures with one of those codes that waiting cannot fix: ssh refusing the
# key or the host key (255), and rrsync refusing the request (rsync sees its
# exit as a broken stream, 12).
NEVER_TRANSIENT = (
    "Permission denied",
    "Host key verification failed",
    "rrsync error",
)
# The one rrsync refusal that waiting does fix: rrsync 3.5.0 locks the
# directory it serves, so a second session for the same machine (a run by hand
# on a host whose timer is still on a version without the local lock) is
# turned away until the first one is done.
RRSYNC_BUSY = "Another instance of rrsync"
# -F /dev/null: ignore ~/.ssh/config so no other IdentityFile (some hosts keep
# an unencrypted, unrestricted key there) can be offered instead of KEY, and
# no ControlMaster socket from an interactive login can be reused, which would
# silently bypass the rrsync restriction. (desktop did exactly that with the
# pre-isolation script: its backups landed in ~tim on big-storage for weeks.)
# The run does share one connection between its own jobs, through a master
# socket of its own in STATE_DIR: that connection is made with KEY, so every
# session on it gets the same forced rrsync command, and desktop's ~40 jobs no
# longer pay ~12 s of cross-site connection setup each. The master goes away
# when the run ends (close_master) or after ControlPersist seconds idle.
# Host keys come from the per-host file the shared ssh config already uses for
# big-storage. rsync splits -e on spaces, so no value here may contain one.
SSH = (
    f"ssh -F /dev/null -i {KEY} -o IdentitiesOnly=yes -o BatchMode=yes"
    f" -o ControlMaster=auto -o ControlPath={STATE_DIR}/ssh -o ControlPersist=120"
    " -o ServerAliveInterval=30 -o ConnectTimeout=20"
    " -o UserKnownHostsFile=~/.ssh/known_hosts.big-storage"
)
# How many left-out symlinks one run names before it just counts the rest.
MAX_LINK_WARNINGS = 5


def machine_label() -> str:
    # Kernel hostname first: the ten64s are configured with their FQDN, and
    # socket.getfqdn() can come back short when DNS has no reverse entry.
    host = socket.gethostname()
    if "." in host:
        return host
    if host in LABELS:
        return LABELS[host]
    fqdn = socket.getfqdn()
    return fqdn if "." in fqdn else host


def rsync_escape(name: str) -> str:
    """Escape a literal file name for use in an rsync filter pattern.

    rsync only treats a backslash as an escape in a pattern that contains a
    wildcard character; in any other pattern it is a literal backslash and
    doubling it would stop the pattern matching.
    """
    if not any(c in name for c in "*?["):
        return name
    return "".join("\\" + c if c in "*?[\\" else c for c in name)


def within(path: str, root: str) -> bool:
    """Whether path is root or lies below it (both already resolved)."""
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def transient(r: subprocess.CompletedProcess) -> bool:
    """Whether a failed rsync looks like a connection blip worth another try."""
    if r.returncode not in RETRY_ON:
        return False
    return RRSYNC_BUSY in r.stderr or not any(s in r.stderr for s in NEVER_TRANSIENT)


def run_rsync(label: str, args: list) -> subprocess.CompletedProcess:
    """Run one rsync job, repeating it after each RETRY_DELAYS on a transient failure."""
    delays = list(RETRY_DELAYS)
    while True:
        r = subprocess.run(args, capture_output=True, text=True, check=False)
        if r.returncode in RSYNC_OK or not delays or not transient(r):
            return r
        delay = delays.pop(0)
        print(
            f"  retry {label}: rsync exit {r.returncode}, again in {delay}s\n"
            f"{r.stderr.strip()[:300]}",
            file=sys.stderr,
        )
        time.sleep(delay)


def profile_sources(home: str) -> list:
    """SOURCES entries for every other Claude Code profile under home.

    A profile is a directory (or a symlink to one) matching PROFILE_GLOB that
    holds at least one of PROFILE_MARKERS, which leaves out scratch
    directories such as ~/.claude-tmp. Only the parts that exist are listed,
    so a profile without todos/ does not produce an hourly "not present" line.
    """
    out = []
    try:
        names = sorted(os.listdir(home))
    except OSError:
        return out
    for name in names:
        root = os.path.join(home, name)
        if not fnmatch.fnmatchcase(name, PROFILE_GLOB) or not os.path.isdir(root):
            continue
        if not any(os.path.exists(os.path.join(root, m)) for m in PROFILE_MARKERS):
            continue
        out.extend(
            (os.path.join(root, part), f"profiles/{name}/{part}", [])
            for part in CONFIG_PARTS
            if os.path.exists(os.path.join(root, part))
        )
    return out


def outside_links(root: str, skip_top=()):
    """Symlinks below root that --safe-links will leave out: (path, target).

    That is every link to a file or directory outside root. Dangling links are
    not listed, nor are links to anything else (Claude Desktop's SingletonSocket
    points at a socket in /tmp): there is nothing to lose. Nor are top-level
    entries named in skip_top, which the caller deals with itself.
    """
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        if dirpath == root:
            dirnames[:] = [d for d in dirnames if d not in skip_top]
            filenames = [f for f in filenames if f not in skip_top]
        for name in [*dirnames, *filenames]:
            path = os.path.join(dirpath, name)
            if not os.path.islink(path):
                continue
            if not (os.path.isfile(path) or os.path.isdir(path)):
                continue
            target = os.path.realpath(path)
            if not within(target, root):
                found.append((path, target))
    return found


def plan_jobs(sources, dest_prefix: str, problems=None):
    """Turn SOURCES into rsync jobs: (label, extra_opts, rsync_src, rsync_dest).

    A source that is not transferred gives (reason, None, None, None). Things
    that will not be backed up and that someone should know about are appended
    to problems (a list of strings) when one is given.

    Arguments are built as strings on purpose. rsync gives a trailing slash on
    the source meaning ("the contents of"), and pathlib drops it: the first
    version of this script passed str(Path("~/.claude/projects/")) and so
    copied the directory *into* projects/, leaving projects/projects/ on the
    server.

    A file is sent into its destination directory under its own name, never to
    a named destination: since rsync 3.5.0 rrsync rewrites an existing
    regular-file destination to /proc/self/fd/N, and rsync then fails with
    "delete_file: unlink(N) failed: Operation not permitted" trying to replace
    that magic link. A file source that is itself a symlink is sent from the
    file it points to, which therefore has to carry the same name.

    A top-level entry of a source directory that is a symlink to a directory
    (desktop keeps some projects in a second config dir and links them into
    ~/.claude/projects) is excluded from the main transfer and sent from its
    resolved path instead. `rsync -a` would copy the link, not the sessions,
    and rrsync refuses the -L/-k options that would follow it. A linked entry
    that the source's own top-level `--exclude=/pattern` filters match is not
    followed: its separate job carries no filters, so following it would send
    exactly what was excluded (e.g. a Cache or Local Storage linked elsewhere).
    Nor is one that points at the home directory or at anything else that
    contains the source: that job would send ~/.ssh and every credential.

    A directory is sent once per run. A source directory, or a top-level
    directory entry of one, whose resolved path an earlier job already sent is
    left out: that is how a profile's projects that are also linked into
    ~/.claude/projects avoid being stored twice. Sources are therefore in
    priority order, ~/.claude first.
    """
    if problems is None:
        problems = []
    home = os.path.realpath(os.path.expanduser("~"))
    jobs = []
    sent = set()
    candidates = []
    for src, name, filters in sources:
        path = os.path.expanduser(src)
        if not os.path.exists(path):
            jobs.append((f"{src}: not present", None, None, None))
            continue
        if not os.path.isdir(path):
            real = os.path.realpath(path)
            if os.path.basename(real) != os.path.basename(path):
                problems.append(
                    f"{src} is a symlink to {real}: not backed up (the names differ)"
                )
                jobs.append((f"{src}: a symlink to another name", None, None, None))
                continue
            parent = os.path.dirname(name)
            dest = f"{dest_prefix}{parent}/" if parent else f"{dest_prefix}./"
            jobs.append((src, list(filters), real, dest))
            continue
        real = os.path.realpath(path)
        if real in sent:
            jobs.append(
                (f"{src}/: already sent by an earlier source", None, None, None)
            )
            continue
        sent.add(real)
        top_excludes = [
            f[len("--exclude=/") :] for f in filters if f.startswith("--exclude=/")
        ]
        linked, left_out, filtered = [], [], []
        for entry in sorted(os.scandir(real), key=lambda e: e.name):
            if any(fnmatch.fnmatchcase(entry.name, p) for p in top_excludes):
                filtered.append(entry.name)
                continue
            if not entry.is_dir(follow_symlinks=True):
                continue
            target = os.path.realpath(entry.path)
            if entry.is_symlink() and (within(home, target) or within(real, target)):
                problems.append(
                    f"{src}/{entry.name} is a symlink to {target}, which contains"
                    " the home or source directory: not followed"
                )
                left_out.append(entry.name)
                continue
            if target in sent:
                left_out.append(entry.name)
                continue
            sent.add(target)
            if entry.is_symlink():
                linked.append((entry.name, target))
        skip_top = [*left_out, *(n for n, _t in linked)]
        excludes = [f"--exclude=/{rsync_escape(n)}" for n in sorted(skip_top)]
        jobs.append(
            (
                f"{src}/",
                [*filters, *excludes],
                f"{real}/",
                f"{dest_prefix}{name}/",
            )
        )
        candidates.extend(outside_links(real, {*skip_top, *filtered}))
        for n, target in linked:
            jobs.append(
                (
                    f"{src}/{n}/ -> {target}/",
                    [],
                    f"{target}/",
                    f"{dest_prefix}{name}/{n}/",
                )
            )
            candidates.extend(outside_links(target))

    # A left-out link only matters when what it points at is not sent anyway.
    roots = [j[2].rstrip("/") for j in jobs if j[2] and j[2].endswith("/")]
    files = {j[2] for j in jobs if j[2] and not j[2].endswith("/")}
    lost = [
        (path, target)
        for path, target in candidates
        if target not in files and not any(within(target, r) for r in roots)
    ]
    problems.extend(
        f"{path} is a symlink to {target}, outside what is sent: not backed up"
        for path, target in lost[:MAX_LINK_WARNINGS]
    )
    if len(lost) > MAX_LINK_WARNINGS:
        problems.append(
            f"{len(lost) - MAX_LINK_WARNINGS} more symlinks point outside what is sent"
        )
    return jobs


def parse_stamp(text: str):
    try:
        return datetime.datetime.strptime(text.strip(), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.UTC
        )
    except ValueError:
        return None


def read_stamp(path: pathlib.Path):
    """The time a state file records; its mtime if the content is damaged.

    None only when the file is missing or unreadable. (An empty last-success,
    as a full disk leaves behind, used to read as "just now" on every failing
    run and so suppressed the warning for good.)
    """
    try:
        stamp = parse_stamp(path.read_text(errors="replace"))
        if stamp is None:
            stamp = datetime.datetime.fromtimestamp(path.stat().st_mtime, datetime.UTC)
    except OSError:
        return None
    return stamp


def write_state(name: str, text: str) -> None:
    """Replace a state file in one step, so a crash or full disk cannot empty it."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_DIR / f".{name}.new"
    tmp.write_text(text)
    os.replace(tmp, STATE_DIR / name)


def describe_age(age: datetime.timedelta) -> str:
    hours = int(age.total_seconds() // 3600)
    return f"{hours // 24} days" if hours >= 48 else f"{hours} hours"


def stale_machines(root: pathlib.Path, now: datetime.datetime, skip: str):
    """Warnings for every machine under root whose backup is too old.

    A machine is a directory with a claude-sessions/ in it. One that has never
    completed a run (no .last-backup) is judged by the age of that directory.
    A machine that is gone for good is silenced by an empty file named
    claude-sessions/.retired.
    """
    out = []
    for sessions in sorted(root.glob("*/claude-sessions")):
        machine = sessions.parent.name
        if machine == skip or (sessions / ".retired").exists():
            continue
        marker = sessions / ".last-backup"
        try:
            if marker.exists():
                # Any client can write this file: never let its content raise.
                stamp = parse_stamp(marker.read_text(errors="replace"))
                if stamp is None:
                    out.append(f"{machine}: unreadable .last-backup")
                    continue
                what = "last backup"
            else:
                stamp = datetime.datetime.fromtimestamp(
                    sessions.stat().st_mtime, datetime.UTC
                )
                what = "no completed backup; directory last changed"
        except OSError:
            out.append(f"{machine}: unreadable .last-backup")
            continue
        if now - stamp > STALE_AFTER:
            out.append(
                f"{machine}: {what} {stamp:%Y-%m-%d %H:%M}Z ({describe_age(now - stamp)} ago)"
            )
    return out


def update_state(succeeded: bool, now: datetime.datetime, extra_warnings) -> list:
    """Record the outcome and rewrite the warning file the shell prints."""
    last_success = STATE_DIR / "last-success"
    first_failure = STATE_DIR / "failing-since"
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ") + "\n"
    warnings = []
    if succeeded:
        write_state("last-success", stamp)
        first_failure.unlink(missing_ok=True)
    else:
        if not first_failure.exists():
            write_state("failing-since", stamp)
        # Age of the last success, or of the first recorded failure on a
        # machine that has never succeeded since this file existed.
        succeeded_at = read_stamp(last_success)
        ref = succeeded_at or read_stamp(first_failure) or now
        if now - ref > STALE_AFTER:
            what = "last succeeded" if succeeded_at else "has been failing since"
            warnings.append(
                f"this machine {what} {ref:%Y-%m-%d %H:%M}Z ({describe_age(now - ref)} ago);"
                " see: journalctl --user -u claude-sessions-backup"
            )
    warnings.extend(extra_warnings)
    write_state("warning", "".join(f"claude-sessions-backup: {w}\n" for w in warnings))
    return warnings


def acquire_lock():
    """Take the one-run-at-a-time lock; None when another run holds it.

    The returned file must stay open for as long as the lock is wanted.
    """
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    handle = open(STATE_DIR / "lock", "w")  # noqa: SIM115 - held for the whole run
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def close_master() -> None:
    """Shut the run's shared ssh connection, if one is still up."""
    r = subprocess.run(
        [*SSH.split(), "-O", "exit", f"tim@{BACKUP_HOST}"],
        capture_output=True,
        text=True,
        check=False,
    )
    # "Control socket connect(...): No such file or directory" is the normal
    # answer when no job got as far as connecting; nothing to report.
    if r.returncode != 0 and "No such file" not in r.stderr:
        print(f"  note: closing the ssh master: {r.stderr.strip()[:200]}")


def finish(failures: int, now: datetime.datetime, extra_warnings) -> int:
    """Record the run's outcome, print any warnings, give the exit code."""
    for w in update_state(failures == 0, now, extra_warnings):
        print(f"  WARNING {w}", file=sys.stderr)
    return 1 if failures else 0


def cannot_start(reason: str) -> int:
    """Refuse to run: 2, which run() records as a failed run.

    A run that could not begin must age into a warning like any other failure.
    """
    print(reason, file=sys.stderr)
    return 2


def main() -> int:
    if shutil.which("rsync") is None:
        return cannot_start("rsync not installed")
    label = machine_label()
    local = socket.gethostname().split(".")[0] == "big-storage"
    if local:
        # Never recreate /backups/machines on the root fs when the volume isn't
        # mounted (as happened after the 2026-10-20 crash).
        if not os.path.ismount("/backups") or not BACKUP_ROOT.is_dir():
            return cannot_start(
                f"/backups is not mounted (or {BACKUP_ROOT} is missing); refusing to back up"
            )
        dest_root = BACKUP_ROOT / label / "claude-sessions"
        dest_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        dest_root.chmod(0o700)
        dest_prefix = f"{dest_root}/"
        rsync_base = ["rsync", *RSYNC_OPTS]
    else:
        if not KEY.exists():
            return cannot_start(
                f"missing ssh key {KEY}; generate it and authorize it on {BACKUP_HOST}"
            )
        # rrsync on the server makes paths relative to this machine's claude-sessions dir.
        dest_prefix = f"tim@{BACKUP_HOST}:"
        rsync_base = ["rsync", *RSYNC_OPTS, *RSYNC_REMOTE_OPTS, "-e", SSH]

    home = os.path.expanduser("~")
    sources = [*SOURCES, *profile_sources(home), *LAST_SOURCES]
    problems = []
    jobs = plan_jobs(sources, dest_prefix, problems)
    todo = [j for j in jobs if j[2] is not None]
    if not todo:
        # A wrong HOME, or a machine Claude Code has never run on: an empty run
        # must not stamp the backup as current.
        return cannot_start(
            f"nothing to back up: none of the sources exist under {home}"
        )

    print(
        f"claude-sessions-backup: {label} -> {'local ' + str(dest_root) if local else BACKUP_HOST}"
    )
    failures = 0
    unreachable = False
    try:
        for index, (job_label, extra, src, dest) in enumerate(jobs):
            if src is None:
                print(f"  skip {job_label}")
                continue
            if unreachable:
                failures += 1
                continue
            r = run_rsync(job_label, [*rsync_base, *extra, src, dest])
            stats = {
                ln.split(":")[0].strip(): ln.split(":", 1)[1].strip()
                for ln in r.stdout.splitlines()
                if ":" in ln
            }
            if r.returncode in RSYNC_OK:
                print(
                    f"  ok   {job_label}: {stats.get('Number of regular files transferred', '?')} files sent, "
                    f"{stats.get('Total transferred file size', '?')} ({stats.get('Number of files', '?')} total)"
                )
                continue
            failures += 1
            print(
                f"  FAIL {job_label}: rsync exit {r.returncode}\n{r.stderr.strip()[:1000]}",
                file=sys.stderr,
            )
            if transient(r):
                unreachable = True
                left = sum(1 for j in jobs[index + 1 :] if j[2])
                print(
                    f"  FAIL {BACKUP_HOST} unreachable after {len(RETRY_DELAYS)} retries:"
                    f" {left} remaining job(s) not attempted",
                    file=sys.stderr,
                )

        # Timestamp marker so the destination shows when the last full run finished.
        # Only a run with no failures moves it: it is what the staleness check reads.
        now = datetime.datetime.now(datetime.UTC)
        stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ") + "\n"
        if failures:
            pass
        elif local:
            (dest_root / ".last-backup").write_text(stamp)
        else:
            # In STATE_DIR, not /tmp: the marker's temporary copy stays private.
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=STATE_DIR) as td:
                marker = pathlib.Path(td) / ".last-backup"
                marker.write_text(stamp)
                r = run_rsync("marker", [*rsync_base, str(marker), f"{dest_prefix}./"])
                if r.returncode != 0:
                    failures += 1
                    print(f"  FAIL marker: {r.stderr.strip()[:500]}", file=sys.stderr)
    finally:
        if not local:
            close_master()

    others = stale_machines(BACKUP_ROOT, now, skip=label) if local else []
    code = finish(failures, now, [*problems, *others])
    print(f"  done at {stamp.strip()} with {failures} failure(s)")
    return code


def other_machine_warnings() -> list:
    """What the warning file now says about anything but this machine's age.

    On big-storage that is the other machines; everywhere, symlinks left out.
    """
    try:
        lines = (STATE_DIR / "warning").read_text().splitlines()
    except FileNotFoundError:
        return []
    texts = [ln.removeprefix("claude-sessions-backup: ") for ln in lines]
    return [t for t in texts if not t.startswith("this machine ")]


def run() -> int:
    """main(), recording a failure however it ends (refusal, crash, SIGTERM).

    Anything unexpected is printed with its traceback and gives exit status 3.
    What the warning file says about other machines (and about symlinks left
    out) is kept: a run that never got to look cannot know they are fine.
    """

    def terminated(signum, _frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, terminated)
    recorded = False
    try:
        code = main()
        # 2 is a refusal before anything was sent; otherwise main() recorded it.
        recorded = code != 2
        return code
    except Exception:  # noqa: BLE001 - whatever it is, it must not pass silently
        traceback.print_exc()
        return 3
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if not recorded:
            # Failing to record must not replace the exit status of the run.
            try:
                finish(1, datetime.datetime.now(datetime.UTC), other_machine_warnings())
            except Exception:  # noqa: BLE001
                traceback.print_exc()


if __name__ == "__main__":
    # Line by line, so the journal shows progress as it happens and a killed
    # run keeps the lines it had printed.
    sys.stdout.reconfigure(line_buffering=True)
    lock = acquire_lock()
    if lock is None:
        print("claude-sessions-backup: another run is in progress; not starting")
        sys.exit(0)
    started = time.monotonic()
    code = run()
    print(f"  took {time.monotonic() - started:.0f}s")
    sys.exit(code)
