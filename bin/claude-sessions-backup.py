#!/usr/bin/env python3
"""Back up this machine's Claude Code session storage to big-storage.

Copies, without ever deleting on the destination:
  ~/.claude/projects/                       transcripts + per-project memory
  ~/.claude/history.jsonl                   prompt history
  ~/.claude/todos/                          per-session todo state
  ~/.claude/sessions/                       live pid -> session id registry
  ~/.config/superpowers/conversation-archive/   episodic-memory plugin archive
  ~/.config/Claude/                         Claude Desktop state (see below)
  ~/.claude-*/                              other profiles (see below)

Destination: /backups/machines/<this-machine>/claude-sessions/ on
big-storage.welland.mithis.com, holding projects/, history.jsonl, todos/,
sessions/, conversation-archive/, claude-desktop/, profiles/ and .last-backup
directly. On big-storage itself this is a local copy; everywhere else it is
rsync over ssh using the dedicated key ~/.ssh/keys/claude-sessions-backup,
which big-storage's authorized_keys pins with rrsync to that one directory (so
a leaked key can only touch its own machine's backup). Run hourly by
claude-sessions-backup.timer.

Claude Desktop: the transcripts of its Code sessions are ordinary Claude Code
sessions and already land in ~/.claude/projects. ~/.config/Claude holds what
the app adds on top: the session index (claude-code-sessions/: titles, cwd,
cliSessionId, starred/archived), Cowork state (local-agent-mode-sessions/),
scratch workspaces, git-shadow refs, claude_desktop_config.json (MCP servers,
preferences) and logs. DESKTOP_EXCLUDES leaves out caches, the bundled Claude
Code binaries (~350 MB per version) and the Chromium login/browser state
(Cookies, config.json's oauth:tokenCache, Local Storage, IndexedDB, ...).

Other profiles: Claude Code run with CLAUDE_CONFIG_DIR=~/.claude-<name> (a
second account, an isolated experiment, an old config dir kept aside) keeps
its own projects/, history.jsonl, todos/ and sessions/ there. Every directory
matching ~/.claude-* that has a projects/ or a history.jsonl is a profile and
is sent to profiles/<directory name>/, with the same four names inside. (Until
2026-11-22 a profile's transcripts were only backed up where something had
symlinked its project directories into ~/.claude/projects, and its prompt
history never was.)

Nothing is sent twice: a project directory that an earlier source already
sent (a profile's project that is symlinked into ~/.claude/projects is the
usual case) is left out of the later one. To restore a profile, take
profiles/<name>/projects/ plus the projects/ entries that ~/.claude/projects
links into it.

Why no --delete: Claude Code's cleanupPeriodDays sweep deletes local
transcripts; the whole point of this backup is that those deletions do NOT
propagate. Transcripts are append-only, so a plain mirror is enough.

Staleness: every run rewrites ~/.local/state/claude-sessions-backup/warning,
which bash/include/claude-sessions-backup prints at shell start. It is empty
while backups are fresh; it names this machine when its last full success is
older than STALE_AFTER, and on big-storage it also names every other machine
whose .last-backup is that old. (From 2026-09-30 to 2026-11-18 every machine
failed hourly and only the journal knew.) A run that cannot even start (no
rsync, no key, /backups not mounted) counts as a failed run for this.

Transient failures: a job whose rsync exits with a connection-level code
(RETRY_ON) is tried again after each delay in RETRY_DELAYS, so a cross-site
tunnel or resolver blip of a minute or two costs nothing. A job that still
fails counts as failed and the timer tries again next hour.

Only one run at a time: a run started while another holds the lock (a manual
run during the hourly one) exits at once without touching the state.
"""

import datetime
import fcntl
import fnmatch
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time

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

# Top-level entries of ~/.config/Claude not worth (or not safe) to back up.
# An exclude list rather than an include list so that new state the app starts
# keeping is picked up without anyone noticing it is missing.
DESKTOP_EXCLUDES = [
    # Regenerable caches and crash/telemetry spool.
    "/Cache",
    "/Code Cache",
    "/GPUCache",
    "/GPUPersistentCache",
    "/DawnGraphiteCache",
    "/DawnWebGPUCache",
    "/Shared Dictionary",
    "/Dictionaries",
    "/Crashpad",
    "/sentry",
    "/fcache",
    "/blob_storage",
    "/ca-bundle.pem",
    "/DIPS*",
    "/declarative_performance_observer.db*",
    "/Singleton*",
    # Bundled Claude Code CLI binaries, re-downloaded by the app.
    "/claude-code",
    # Login and browser session state: credentials, not history.
    "/config.json",
    "/Cookies*",
    "/Local State",
    "/Local Storage",
    "/Session Storage",
    "/IndexedDB",
    "/WebStorage",
    "/Partitions",
    "/Network Persistent State",
    "/TransportSecurity",
    "/Trust Tokens*",
    # Token store of Desktop's SSH-remote feature (empty until it is used).
    "/ssh-remote-server-state.json",
    # Standard Chromium credential/session stores this app version does not
    # create yet; listed so a future Electron upgrade cannot start sending them.
    "/Network",
    "/Login Data*",
    "/Web Data*",
    "/Service Worker",
    "/SharedStorage*",
    "/Sessions",
]

# (source, path under claude-sessions/, extra rsync filter options). Whether a
# source is a directory or a file is decided when it is looked at; see
# plan_jobs() for how each is sent. profile_sources() adds the other profiles.
SOURCES = [
    ("~/.claude/projects", "projects", []),
    ("~/.claude/history.jsonl", "history.jsonl", []),
    ("~/.claude/todos", "todos", []),
    ("~/.claude/sessions", "sessions", []),
    ("~/.config/superpowers/conversation-archive", "conversation-archive", []),
    (
        "~/.config/Claude",
        "claude-desktop",
        [f"--exclude={p}" for p in DESKTOP_EXCLUDES],
    ),
]

# What a profile directory (~/.claude-<name>) is recognised by, and what is
# taken from it: the same four things as from ~/.claude itself.
PROFILE_GLOB = ".claude-*"
PROFILE_MARKERS = ("projects", "history.jsonl")
PROFILE_PARTS = ("projects", "history.jsonl", "todos", "sessions")

RSYNC_OPTS = [
    "-a",
    "--partial",
    # Create missing parents of a nested destination (profiles/<name>/...).
    "--mkpath",
    "--timeout=900",
    "--exclude=*.tmp",
    "--exclude=*.lock",
    "--stats",
]
# 24 = "some source files vanished": normal while sessions are being written.
RSYNC_OK = (0, 24)
# Added for transfers over ssh only. Transcripts are JSON text and compress
# several-fold, and desktop reaches big-storage over a ~1 MB/s cross-site link
# (2026-11-22: 100 MB took most of two minutes).
RSYNC_REMOTE_OPTS = ["--compress"]
# Exit codes of a transfer that never got going, as opposed to one that ran and
# hit a file problem: ssh could not resolve, connect or authenticate (255), the
# stream broke (12) or an I/O timeout hit (30). Between the sites these are what
# a WireGuard or resolver blip looks like (2026-11-20 on ten64.monarto: one run
# lost to "Could not resolve hostname" during an eth9 carrier flap, the next
# hour fine), so the job is run again after each delay in RETRY_DELAYS. An
# authentication refusal also exits 255 but is never transient: not retried.
RETRY_ON = (12, 30, 255)
RETRY_DELAYS = (30, 90)
# -F /dev/null: ignore ~/.ssh/config so no other IdentityFile (some hosts keep
# an unencrypted, unrestricted key there) can be offered instead of KEY, and
# no ControlMaster socket from an interactive login can be reused, which would
# silently bypass the rrsync restriction. (desktop did exactly that with the
# pre-isolation script: its backups landed in ~tim on big-storage for weeks.)
# Host keys come from the per-host file the shared ssh config already uses for
# big-storage (rsync splits -e on spaces, so only one file can be named here).
SSH = (
    f"ssh -F /dev/null -i {KEY} -o IdentitiesOnly=yes -o BatchMode=yes"
    " -o ControlMaster=no -o ControlPath=none -o ConnectTimeout=20"
    " -o UserKnownHostsFile=~/.ssh/known_hosts.big-storage"
)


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
    """Escape a literal file name for use in an rsync filter pattern."""
    return "".join("\\" + c if c in "*?[\\" else c for c in name)


def transient(r: subprocess.CompletedProcess) -> bool:
    """Whether a failed rsync looks like a connection blip worth another try."""
    return r.returncode in RETRY_ON and "Permission denied" not in r.stderr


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
            for part in PROFILE_PARTS
            if os.path.exists(os.path.join(root, part))
        )
    return out


def plan_jobs(sources, dest_prefix: str):
    """Turn SOURCES into rsync jobs: (label, extra_opts, rsync_src, rsync_dest).

    A source that is not transferred gives (reason, None, None, None).

    Arguments are built as strings on purpose. rsync gives a trailing slash on
    the source meaning ("the contents of"), and pathlib drops it: the first
    version of this script passed str(Path("~/.claude/projects/")) and so
    copied the directory *into* projects/, leaving projects/projects/ on the
    server.

    A file is sent into its destination directory under its own name, never to
    a named destination: since rsync 3.5.0 rrsync rewrites an existing
    regular-file destination to /proc/self/fd/N, and rsync then fails with
    "delete_file: unlink(N) failed: Operation not permitted" trying to replace
    that magic link.

    A top-level entry of a source directory that is a symlink to a directory
    (desktop keeps some projects in a second config dir and links them into
    ~/.claude/projects) is excluded from the main transfer and sent from its
    resolved path instead. `rsync -a` would copy the link, not the sessions,
    and rrsync refuses the -L/-k options that would follow it. A linked entry
    that the source's own top-level `--exclude=/pattern` filters match is not
    followed: its separate job carries no filters, so following it would send
    exactly what was excluded (e.g. a Cache or Local Storage linked elsewhere).

    A directory is sent once per run. A source directory, or a top-level
    directory entry of one, whose resolved path an earlier job already sent is
    left out: that is how a profile's projects that are also linked into
    ~/.claude/projects avoid being stored twice. Sources are therefore in
    priority order, ~/.claude first.
    """
    jobs = []
    sent = set()
    for src, name, filters in sources:
        path = os.path.expanduser(src)
        if not os.path.exists(path):
            jobs.append((f"{src}: not present", None, None, None))
            continue
        if not os.path.isdir(path):
            parent = os.path.dirname(name)
            dest = f"{dest_prefix}{parent}/" if parent else f"{dest_prefix}./"
            jobs.append((src, list(filters), path, dest))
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
        linked, left_out = [], []
        for entry in sorted(os.scandir(real), key=lambda e: e.name):
            if not entry.is_dir(follow_symlinks=True) or any(
                fnmatch.fnmatchcase(entry.name, p) for p in top_excludes
            ):
                continue
            target = os.path.realpath(entry.path)
            if target in sent:
                left_out.append(entry.name)
                continue
            sent.add(target)
            if entry.is_symlink():
                linked.append((entry.name, target))
        excludes = [
            f"--exclude=/{rsync_escape(n)}"
            for n in sorted([*left_out, *(n for n, _t in linked)])
        ]
        jobs.append(
            (
                f"{src}/",
                [*filters, *excludes],
                f"{real}/",
                f"{dest_prefix}{name}/",
            )
        )
        jobs.extend(
            (f"{src}/{n}/ -> {target}/", [], f"{target}/", f"{dest_prefix}{name}/{n}/")
            for n, target in linked
        )
    return jobs


def parse_stamp(text: str):
    try:
        return datetime.datetime.strptime(text.strip(), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.UTC
        )
    except ValueError:
        return None


def describe_age(age: datetime.timedelta) -> str:
    hours = int(age.total_seconds() // 3600)
    return f"{hours // 24} days" if hours >= 48 else f"{hours} hours"


def stale_machines(root: pathlib.Path, now: datetime.datetime, skip: str):
    """Warnings for every machine under root whose .last-backup is too old."""
    out = []
    for marker in sorted(root.glob("*/claude-sessions/.last-backup")):
        machine = marker.parent.parent.name
        if machine == skip:
            continue
        try:
            stamp = parse_stamp(marker.read_text())
        except OSError:
            stamp = None
        if stamp is None:
            out.append(f"{machine}: unreadable .last-backup")
        elif now - stamp > STALE_AFTER:
            out.append(
                f"{machine}: last backup {stamp:%Y-%m-%d %H:%M}Z ({describe_age(now - stamp)} ago)"
            )
    return out


def update_state(succeeded: bool, now: datetime.datetime, extra_warnings) -> list:
    """Record the outcome and rewrite the warning file the shell prints."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    last_success = STATE_DIR / "last-success"
    first_failure = STATE_DIR / "failing-since"
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ") + "\n"
    warnings = []
    if succeeded:
        last_success.write_text(stamp)
        first_failure.unlink(missing_ok=True)
    else:
        if not first_failure.exists():
            first_failure.write_text(stamp)
        # Age of the last success, or of the first recorded failure on a
        # machine that has never succeeded since this file existed.
        ref_file = last_success if last_success.exists() else first_failure
        ref = parse_stamp(ref_file.read_text()) or now
        if now - ref > STALE_AFTER:
            what = (
                "last succeeded" if last_success.exists() else "has been failing since"
            )
            warnings.append(
                f"this machine {what} {ref:%Y-%m-%d %H:%M}Z ({describe_age(now - ref)} ago);"
                " see: journalctl --user -u claude-sessions-backup"
            )
    warnings.extend(extra_warnings)
    text = "".join(f"claude-sessions-backup: {w}\n" for w in warnings)
    (STATE_DIR / "warning").write_text(text)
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


def finish(failures: int, now: datetime.datetime, extra_warnings) -> int:
    """Record the run's outcome, print any staleness warnings, give the exit code."""
    for w in update_state(failures == 0, now, extra_warnings):
        print(f"  WARNING {w}", file=sys.stderr)
    return 1 if failures else 0


def cannot_start(reason: str) -> int:
    """A run that could not begin is a failed run: it must age into a warning too."""
    print(reason, file=sys.stderr)
    finish(1, datetime.datetime.now(datetime.UTC), [])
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
        dest_root.mkdir(parents=True, exist_ok=True)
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

    print(
        f"claude-sessions-backup: {label} -> {'local ' + str(dest_root) if local else BACKUP_HOST}"
    )
    sources = [*SOURCES, *profile_sources(os.path.expanduser("~"))]
    failures = 0
    for job_label, extra, src, dest in plan_jobs(sources, dest_prefix):
        if src is None:
            print(f"  skip {job_label}")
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
        else:
            failures += 1
            print(
                f"  FAIL {job_label}: rsync exit {r.returncode}\n{r.stderr.strip()[:1000]}",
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
        with tempfile.TemporaryDirectory() as td:
            marker = pathlib.Path(td) / ".last-backup"
            marker.write_text(stamp)
            r = run_rsync("marker", [*rsync_base, str(marker), f"{dest_prefix}./"])
            if r.returncode != 0:
                failures += 1
                print(f"  FAIL marker: {r.stderr.strip()[:500]}", file=sys.stderr)

    others = stale_machines(BACKUP_ROOT, now, skip=label) if local else []
    code = finish(failures, now, others)
    print(f"  done at {stamp.strip()} with {failures} failure(s)")
    return code


if __name__ == "__main__":
    lock = acquire_lock()
    if lock is None:
        print("claude-sessions-backup: another run is in progress; not starting")
        sys.exit(0)
    started = time.monotonic()
    code = main()
    print(f"  took {time.monotonic() - started:.0f}s")
    sys.exit(code)
