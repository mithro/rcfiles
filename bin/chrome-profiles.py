#!/usr/bin/env python3
"""Report every Chrome profile on this machine: the running browser and its
root pid, the Chrome sign-in, sync, and the Claude in Chrome extension's state.

Read-only and offline. It reads Chrome's own files and /proc; it never starts,
signals or attaches to a browser, and never prints tokens. Standard library
only. Linux only.

  chrome-profiles.py                    # boxed table for a terminal
  chrome-profiles.py --format markdown  # table to paste into a document
  chrome-profiles.py --json             # machine readable (--format json)
  chrome-profiles.py --web-logins       # add the Google web logins column
  chrome-profiles.py --cache            # also look in ~/.cache (Playwright)
  chrome-profiles.py --scan DIR         # also walk DIR, however deep

Where it looks. A user-data-dir is any directory holding a `Local State` file
that either lists profiles in `profile.info_cache` or, as a headless browser
leaves it, sits beside a `Default` or `Profile N` directory with Preferences
(Electron apps have the file but neither).
  $XDG_CONFIG_HOME/*            Chrome, Chromium and anything started with
                                --user-data-dir=~/.config/<name>
  ~/chrome/*                    the chrome-personal.sh / chrome-work.sh dirs
  ~/.local/share, ~/.local/state  to a limited depth
  ~/snap, ~/.var/app            snap and flatpak browsers
  every running browser         wherever its --user-data-dir points
Throwaway profiles in ~/.cache, tmp/ directories and repositories are only
found with --cache or --scan, or while a browser is running on them.

Where each fact comes from:
  profiles     <user-data-dir>/Local State -> profile.info_cache
  chrome login info_cache[..].user_name (the account Chrome itself is signed
               in to)
  sync         <profile>/Preferences -> google.services.consented_to_sync and
               sync.has_setup_completed. A profile Chrome has migrated to
               "signed in without full sync" shows as off though some data
               still syncs.
  web logins   <profile>/Preferences -> account_info (Google accounts signed
               in on the web in that profile; not the same as the Chrome login)
  running      /proc: a chrome or chromium executable with no --type= argument
               is a browser; its --user-data-dir (or the channel default)
               names the directory. That pid is the root of its process tree;
               of several on one directory, the one that started first.
               Chrome usually rewrites its command line with spaces, which
               cannot always be split back: a directory that no longer exists
               keeps a URL that followed it. The rewrite also wipes the
               browser's environment, so a default directory is worked out
               from this tool's own $HOME and $XDG_CONFIG_HOME (the same
               thing for a browser of the same user), and `display` is
               usually null. Flatpak, Fedora and Chrome for Testing defaults
               and $CHROME_CONFIG_HOME are not known: such a browser is noted
               under the table with no profile list unless its directory is
               found by the search.
  windows     Local State -> profile.last_active_profiles. One browser
               process serves every profile in its directory, so this is the
               only record of which profiles have windows; written lazily.
  lock         <user-data-dir>/SingletonLock, a symbolic link whose text is
               "<hostname>-<pid>" of the browser that has the directory. Chrome
               leaves it behind when it crashes. It is compared with the
               browser found running on the directory and with /proc, and only
               shows when something is off: in the running column and in a
               note under the table (see "singleton_lock" below for the
               states; several stale locks share one note). A lock from
               another hostname cannot be judged. This tool never changes a
               lock.
  claude ext   <profile>/Preferences (or Secure Preferences)
               -> extensions.settings.<extension id>; version from its manifest
  enabled      the same entry: an empty `disable_reasons` list means enabled
               (older Chrome: `state` == 1)
  account      the extension's chrome.storage.local, a LevelDB in
               <profile>/Local Extension Settings/<extension id>: `accountUuid`
               and `tokenOrg.uuid`. The extension stores no email address.
  email        looked up from the account UUID in two places: ~/.claude.json
               `oauthAccount` (the account Claude Code uses), and the claude.ai
               site data (IndexedDB) of every profile found, where the
               signed-in account's UUID and email sit side by side. The second
               is a best guess (the nearest email, by majority) and is marked
               "~" in the tables; `email_source` says which it was. "?" means
               no profile on this machine has that account's claude.ai data.
  signed in    `tokenScope` present and no `lastAuthFailureReason`. This is
               the extension's last recorded state, not a live check.
  pw store     which key encrypted the directory's cookies, saved passwords
               and sign-in tokens, read from the three-byte tag that starts
               every encrypted value in each profile's Cookies, Login Data and
               Web Data (SQLite, opened immutable: no lock, no side files):
                 basic    v10, the key built into Chrome (--password-store=basic,
                          or no keyring answered)
                 keyring  v11, a key kept in the desktop keyring (Secret
                          Service / gnome-libsecret, or KWallet)
                 portal   v12, a key from the desktop portal's secret
                 MIXED    more than one of these, with counts
                 ?        no encrypted value yet, or none readable
               Directories of different kinds cannot exchange profiles
               without losing logins. A running browser's --password-store=
               flag is added when it differs ("BUT flag ..." when it asks for
               another store than the data is in). Only counts are reported.
               A non-empty -wal file beside a database (a browser has it
               open in WAL mode, or left it behind in a crash) may hold newer
               values and is not read; such databases are listed in
               "wal_unread" and noted under the table.

JSON shape:
  {"user_data_dirs": [{"user_data_dir": str,
                       "running": null | {"pid", "exe", "password_store",
                                          "display", "cdp_port"},
                       "password_store": {
                           "flag": null | str,       --password-store= value
                           "on_disk": null | "basic" | "keyring" | "portal"
                                      | "mixed",
                           "values": {"basic": int, "keyring": int,
                                      "portal": int, "other": int},
                           "unreadable": [{"file": str, "error": str}],
                           "wal_unread": [str],      files with a -wal beside
                           "disagreement": null | str},
                       "singleton_lock": {"state", "target", "hostname", "pid",
                                          "pid_alive", "detail"},
                       "profiles": [{"dir", "name", "exists", "chrome_signin",
                                     "sync", "web_accounts", "windows_open",
                                     "claude_extension": {...}}]}],
   "errors": [{"user_data_dir": str | null, "error": str}],
   "unmatched_running": {user-data-dir: {...}}}
  claude_extension is {"installed": false}, or "installed", "version",
  "enabled", "disable_reasons", "account_email", "email_source" and, once
  the extension has storage, "account_uuid", "org_uuid", "signed_in",
  "auth_failure", "browser_name", "device_id".
The JSON holds no tokens, but the account, organisation and device IDs and the
email addresses identify you: read it through before pasting it anywhere.

A file or profile that could not be made sense of is listed in "errors" (and
noted under the tables) instead of stopping the report; the rest of its
directory is still reported. "user_data_dir" is null for ~/.claude.json, the
email lookup (claude.ai site data that could not be read included) and a
--scan directory that is not there. What is reported next to such an error
comes from the files that could be read, so it may be out of date.

Profiles listed in Local State whose directory is gone have "exists": false;
the tables leave them out and say how many were skipped.
"singleton_lock" is the directory's SingletonLock: "target" is the link's text
and "hostname" and "pid" its two halves (null when there is no link, or it does
not parse); "pid_alive" is whether that pid is running here (null when not
judged);
"detail" is a sentence for a person, null when all is normal. "state" is one of
  "none"        no lock, and no browser or a headless shell (it takes none)
  "live"        names this host and the browser running on the directory
  "held"        names this host and a running process that was not recognised
                as the directory's browser, and has files open in it or could
                not be inspected (see singleton_lock() for the cases)
  "stale"       names this host and a pid that is not running, or is seen not
                to be using this directory, or is another user's (pids are
                reused)
  "other_host"  names another hostname; cannot be judged from this machine
  "missing"     a browser is running on the directory but there is no lock
  "mismatch"    a browser is running on the directory, lock names another pid
  "malformed"   not a symbolic link, or its text is not <hostname>-<pid>
  "unreadable"  could not be read
"""

import argparse
import glob
import json
import math
import os
import re
import socket
import sqlite3
import stat
import struct
import sys
import time
import unicodedata
import urllib.parse
from collections import Counter

EXTENSION_ID = "fcoeoabgfenejglbffodgkkbkcdhcgfn"  # Claude in Chrome (Web Store)

# The old headless mode as its own binary. It takes no SingletonLock (seen
# with Chrome for Testing's chrome-headless-shell 1248: a fresh directory gets
# Default/ and DevToolsActivePort only). `chrome --headless=new` of a current
# Chrome is the full browser and does take one; older Chrome's headless mode
# inside the chrome binary was not looked at.
HEADLESS_SHELL_EXES = {"chrome-headless-shell", "headless_shell"}
BROWSER_EXES = {"chrome", "chromium", "chromium-browser"} | HEADLESS_SHELL_EXES
# Where a browser keeps its profiles when started without --user-data-dir:
# (executable path prefix, directory relative to $XDG_CONFIG_HOME or to ~).
DEFAULT_DIRS = [
    ("/opt/google/chrome/", "config", "google-chrome"),
    ("/opt/google/chrome-beta/", "config", "google-chrome-beta"),
    ("/opt/google/chrome-unstable/", "config", "google-chrome-unstable"),
    ("/opt/google/chrome-canary/", "config", "google-chrome-canary"),
    ("/usr/lib/chromium/", "config", "chromium"),
    ("/usr/lib/chromium-browser/", "config", "chromium"),
    ("/snap/chromium/", "home", "snap/chromium/common/chromium"),
]
# (directory relative to ~, how many levels below it a user-data-dir may sit).
SEARCH_ROOTS = [
    ("chrome", 1),
    (".local/share", 4),
    (".local/state", 2),
    ("snap", 4),
    (".var/app", 4),
]
PRUNE = {"node_modules", ".git", "Trash", "Steam"}
# LevelDB writes tables of a few MiB and rolls its log at about 4 MiB; each
# file is read whole, so anything far beyond that is refused, not loaded.
MAX_LEVELDB_FILE = 256 << 20
OUT_OF_TIME = "the time allowed for reading this report's files is used up"
# Preferences and Local State are read whole too; a busy profile's run to
# a few MiB.
MAX_JSON_FILE = 64 << 20
# A block is a few KiB unless one value is larger; Chrome's are far below this.
MAX_LEVELDB_BLOCK = 64 << 20
# Blocks may still unpack to a great many tiny entries. Chrome's files hold
# thousands; reading stops at this many, which takes about a second.
MAX_LEVELDB_ENTRIES = 1_000_000


# --- a minimal read-only LevelDB reader ------------------------------------
# Chrome keeps the LOCK of a live database, so a real LevelDB library cannot
# open it. Reading the files directly needs no lock. Enough of the format is
# implemented to list every live key: write-ahead logs, tables, Snappy.


def varint(buf, pos):
    result = 0
    # Ten bytes hold 64 bits. Without the limit a damaged file's run of 0xff
    # bytes is read as one ever-longer number, which takes quadratic time.
    for shift in range(0, 70, 7):
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
    raise ValueError("varint longer than ten bytes")


def snappy_decompress(buf):
    # The block starts with its uncompressed length. Holding the output to
    # it keeps a few MiB of copy instructions from unpacking into gigabytes.
    declared, pos = varint(buf, 0)
    if declared > MAX_LEVELDB_BLOCK:
        raise ValueError("a block claims to unpack to more than any real one")
    out = bytearray()
    while pos < len(buf):
        if len(out) > declared:
            raise ValueError("a block unpacks to more than it declares")
        tag = buf[pos]
        pos += 1
        kind = tag & 3
        if kind == 0:  # literal
            length = tag >> 2
            if length >= 60:
                nbytes = length - 59
                length = int.from_bytes(buf[pos : pos + nbytes], "little")
                pos += nbytes
            length += 1
            out += buf[pos : pos + length]
            pos += length
            continue
        if kind == 1:  # copy, 1-byte offset
            length = ((tag >> 2) & 7) + 4
            offset = ((tag >> 5) << 8) | buf[pos]
            pos += 1
        else:  # copy, 2- or 4-byte offset
            nbytes = 2 if kind == 2 else 4
            length = (tag >> 2) + 1
            offset = int.from_bytes(buf[pos : pos + nbytes], "little")
            pos += nbytes
        start = len(out) - offset
        if offset >= length:
            out += out[start : start + length]
        else:  # overlapping copy repeats the last `offset` bytes
            for i in range(length):
                out.append(out[start + i])
    if len(out) != declared:
        raise ValueError("a block does not unpack to the length it declares")
    return bytes(out)


def read_block(data, offset, size):
    raw = data[offset : offset + size]
    if data[offset + size] == 1:
        raw = snappy_decompress(raw)
    elif data[offset + size] != 0:
        raise ValueError("unsupported block compression")
    end = len(raw) - 4 - 4 * struct.unpack("<I", raw[-4:])[0]
    pos, key = 0, b""
    while pos < end:
        shared, pos = varint(raw, pos)
        unshared, pos = varint(raw, pos)
        value_len, pos = varint(raw, pos)
        key = key[:shared] + raw[pos : pos + unshared]
        pos += unshared
        yield key, raw[pos : pos + value_len]
        pos += value_len


def read_table(data):
    """Yield (sequence, kind, key, value) from an .ldb file; kind 1 = live, 0 = deleted."""
    footer = data[-48:]
    if footer[-8:] != bytes.fromhex("57fb808b247547db"):
        raise ValueError("not a LevelDB table")
    _, pos = varint(footer, 0)
    _, pos = varint(footer, pos)
    index_offset, pos = varint(footer, pos)
    index_size, pos = varint(footer, pos)
    read_to = 0
    for _, handle in read_block(data, index_offset, index_size):
        block_offset, p = varint(handle, 0)
        block_size, p = varint(handle, p)
        # A real table lists its blocks in file order, each after the last.
        # One built to list a block twice, or blocks that overlap, would be
        # read many times over.
        if block_offset < read_to:
            raise ValueError("a data block is listed twice or overlaps another")
        read_to = block_offset + block_size
        for internal_key, value in read_block(data, block_offset, block_size):
            trailer = struct.unpack("<Q", internal_key[-8:])[0]
            yield trailer >> 8, trailer & 0xFF, internal_key[:-8], value


def read_log(data):
    """Yield (sequence, kind, key, value) from a .log file (32 KiB blocks of record fragments)."""
    pos, record = 0, b""
    while pos + 7 <= len(data):
        if 32768 - pos % 32768 < 7:  # too little room for a header: block padding
            pos += 32768 - pos % 32768
            continue
        length, kind = struct.unpack("<HB", data[pos + 4 : pos + 7])
        if kind == 0:  # preallocated or zeroed tail
            break
        fragment = data[pos + 7 : pos + 7 + length]
        pos += 7 + length
        if kind in (1, 2):  # full, or first fragment
            record = b""
        record += fragment
        if kind not in (1, 4) or len(record) < 12:  # not yet the last fragment
            continue
        sequence, count = struct.unpack("<QI", record[:12])
        p = 12
        for i in range(count):
            entry_kind = record[p]
            key_len, p = varint(record, p + 1)
            key = record[p : p + key_len]
            p += key_len
            value = b""
            if entry_kind == 1:
                value_len, p = varint(record, p)
                value = record[p : p + value_len]
                p += value_len
            yield sequence + i, entry_kind, key, value


def leveldb_entries(directory, problems, label=None, deadline=math.inf):
    """Every record in a LevelDB directory, newest and oldest alike.

    Tolerates a file changing underfoot. A file (or the directory) that could
    not be read gets a line in `problems`, naming it under `label` (default:
    the directory's own name), and the other files are still read: what the
    caller concludes from them may then be out of date, and it can say so.

    The files are whatever was found on disk, so the work is bounded: at most
    MAX_LEVELDB_ENTRIES are taken from one file, and no file is started after
    `deadline` (a time.monotonic() value).
    """
    label = label or os.path.basename(directory)
    try:
        names = sorted(os.listdir(directory))
    except OSError as e:
        problems.append(f"{label}: {type(e).__name__}: {e.strerror or e}")
        return
    for name in names:
        reader = (
            read_table
            if name.endswith(".ldb")
            else read_log
            if name.endswith(".log")
            else None
        )
        path = os.path.join(directory, name)
        if not reader or not os.path.isfile(path):  # a FIFO would block the read
            continue
        if time.monotonic() > deadline:
            problems.append(f"{label}: not all read: {OUT_OF_TIME}")
            return
        try:
            if os.path.getsize(path) > MAX_LEVELDB_FILE:
                raise ValueError("too large to be a LevelDB file; skipped")
            with open(path, "rb") as f:
                data = f.read()
            for count, entry in enumerate(reader(data)):
                if count >= MAX_LEVELDB_ENTRIES:
                    raise ValueError(
                        "more entries than any real LevelDB file; the rest skipped"
                    )
                yield entry
        except FileNotFoundError:
            continue  # compacted away since the directory was listed
        except OSError as e:
            problems.append(f"{label}/{name}: {type(e).__name__}: {e.strerror or e}")
        except (ValueError, IndexError, struct.error) as e:
            problems.append(f"{label}/{name}: {type(e).__name__}: {e}")


def leveldb_dict(directory, problems, label=None, deadline=math.inf):
    """The database's current contents: the newest live value of each key."""
    newest = {}
    for sequence, kind, key, value in leveldb_entries(
        directory, problems, label, deadline
    ):
        if key not in newest or newest[key][0] < sequence:
            newest[key] = (sequence, kind, value)
    return {k: v for k, (_, kind, v) in newest.items() if kind == 1}


# --- finding browsers and profiles -------------------------------------------


def tilde(path):
    """`path` with the home directory written as ~, for a message."""
    if path == home() or path.startswith(home() + os.sep):
        return "~" + path[len(home()) :]
    return path


def load_json(path, problems=None):
    """The JSON object in the file `path`, or None.

    A missing file is normal and silent. One that is there but cannot be read
    as a JSON object gets a line in `problems`, so that it is reported rather
    than mistaken for "nothing recorded".
    """
    try:
        if not os.path.isfile(path):  # also keeps a FIFO from blocking the read
            if os.path.lexists(path):
                raise ValueError("not a regular file")
            return None
        if os.path.getsize(path) > MAX_JSON_FILE:
            raise ValueError("too large to be one of Chrome's files; not read")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise TypeError("not a JSON object")
    except (OSError, ValueError, TypeError) as e:
        if problems is not None:
            problems.append(f"{os.path.basename(path)}: {type(e).__name__}: {e}")
        return None
    return data


def dig(obj, *keys):
    """obj[key][key]..., or None as soon as a level is missing or is not an object."""
    for key in keys:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def text(value):
    """`value` if it is a non-empty string, else None: Chrome's files are read as found."""
    return value if isinstance(value, str) and value else None


def plain(value, items=16):
    """`value` as a report can hold it whatever a file had there.

    A number, true, false or null stays; a string is cut to 200 characters; a
    list keeps its first `items` entries, each made plain, with a list or
    object inside it replaced by "?"; an object is "?". Printing and encoding
    the report then cannot be made slow, or to recurse until Python gives up.
    """
    if isinstance(value, str):
        return value[:200]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, list):
        return ["?" if isinstance(v, (list, dict)) else plain(v) for v in value[:items]]
    return "?"


def home():
    return os.path.expanduser("~")


def config_home(env=os.environ):
    """$XDG_CONFIG_HOME, or ~/.config, as `env` has them.

    An `env` that names neither, as a running browser's usually does because
    it reads empty, means this tool's own: both of them, not just $HOME.
    """
    if env.get("XDG_CONFIG_HOME"):
        return env["XDG_CONFIG_HOME"]
    if env.get("HOME"):
        return os.path.join(env["HOME"], ".config")
    return os.environ.get("XDG_CONFIG_HOME") or os.path.join(home(), ".config")


def parse_cmdline(raw, cwd=None):
    """(is a browser rather than a child, {--option: value}) from /proc/<pid>/cmdline.

    A real argv is NUL separated. Chrome usually rewrites its command line
    with spaces instead (the browser as well as its children); that form is
    cut before each " --option", so a value keeps its own spaces but also
    swallows any positional argument after it, such as a URL. Two values are
    repaired: the port is cut back to its digits, and --user-data-dir drops
    trailing words until what is left is a directory. A relative
    --user-data-dir is taken from `cwd`, the browser's working directory.
    """
    raw = raw.rstrip("\0")
    spaced = "\0" not in raw
    args = re.split(r" +(?=--)", raw) if spaced else raw.split("\0")
    opts = dict(a.split("=", 1) for a in args if a.startswith("--") and "=" in a)
    if "--remote-debugging-port" in opts:
        opts["--remote-debugging-port"] = re.match(
            r"\d*", opts["--remote-debugging-port"]
        ).group()
    udd = opts.get("--user-data-dir")
    if udd:
        words = udd.split(" ")
        candidates = (
            [" ".join(words[:n]) for n in range(len(words), 0, -1)] if spaced else [udd]
        )
        candidates = [os.path.join(cwd or "", c) for c in candidates]
        opts["--user-data-dir"] = next(filter(os.path.isdir, candidates), candidates[0])
    return "--type" not in opts, opts


def default_user_data_dir(exe, env):
    for prefix, base, rel in DEFAULT_DIRS:
        if not exe.startswith(prefix):
            continue
        if base == "config":
            return os.path.join(config_home(env), rel)
        # A snap sees a private $HOME; these name the directories it really uses.
        if env.get("SNAP_USER_COMMON"):
            return os.path.join(env["SNAP_USER_COMMON"], os.path.basename(rel))
        return os.path.join(env.get("SNAP_REAL_HOME") or home(), rel)
    return None


def start_time(proc):
    """When the process started, in clock ticks since boot.

    Infinity if that cannot be read, which sorts it last: a process that is
    just exiting must not be taken for the oldest.
    """
    try:
        with open(proc + "/stat", "rb") as f:
            # Field 22. The name in field 2 may hold spaces and brackets, so
            # count from the last ")": state is then field 3.
            return int(f.read().rpartition(b")")[2].split()[19])
    except (OSError, ValueError, IndexError):
        return math.inf


def running_browsers(proc_root="/proc"):
    """{user-data-dir: {pid, exe, password_store, display, cdp_port}} for every Chrome browser process."""
    candidates = []
    for proc in glob.glob(os.path.join(proc_root, "[0-9]*")):
        pid = int(os.path.basename(proc))
        try:
            exe = os.readlink(proc + "/exe")
            exe = exe.removesuffix(" (deleted)")  # replaced by an update while running
            if os.path.basename(exe) not in BROWSER_EXES:
                continue
            try:
                cwd = os.readlink(proc + "/cwd")
            except OSError:
                cwd = None  # only needed for a relative --user-data-dir
            with open(proc + "/cmdline", "rb") as f:
                is_browser, opts = parse_cmdline(
                    f.read().decode("utf-8", "replace"), cwd
                )
            if not is_browser:
                continue  # renderer, GPU, utility, zygote, crashpad
            # Usually empty: the rewritten command line of a real Chrome
            # overruns its environment. The values then come from this tool's
            # own environment, which is right for a browser of the same user
            # and session and a guess otherwise.
            with open(proc + "/environ", "rb") as f:
                env = dict(
                    e.split("=", 1)
                    for e in f.read().decode("utf-8", "replace").split("\0")
                    if "=" in e
                )
        except OSError:
            continue  # exited, or not ours to read
        candidates.append((start_time(proc), pid, exe, opts, env))
    found = {}
    # Oldest first, and the first claim on a directory stands: a later `chrome
    # URL` that only hands its URL to the running browser must not replace it.
    # Pids are the tie-break only; they wrap, so they do not give the order.
    for _, pid, exe, opts, env in sorted(candidates, key=lambda c: c[:2]):
        udd = (
            opts.get("--user-data-dir")
            or env.get("CHROME_USER_DATA_DIR")
            or default_user_data_dir(exe, env)
            or f"?unknown-default-for:{exe}:{pid}"
        )
        if not udd.startswith("?"):
            # Relative, and the browser's working directory could not be read.
            udd = (
                os.path.realpath(udd)
                if os.path.isabs(udd)
                else f"?relative:{udd}:{pid}"
            )
        if udd in found:
            continue
        port = opts.get("--remote-debugging-port")
        if port is not None:
            path = os.path.join(udd, "DevToolsActivePort")
            try:  # with port 0 Chrome writes the port it really chose here
                if os.path.isfile(path):  # and nothing that would block or stall
                    with open(path, "rb") as f:
                        digits = re.match(rb"\d*", f.readline(64)).group()
                    port = digits.decode() or port
            except OSError:
                pass
        found[udd] = {
            "pid": pid,
            "exe": exe,
            "password_store": password_store_flag(opts),
            # Both are reported: which one Chrome draws on depends on its ozone
            # platform choice, which a browser's command line need not show.
            # None for most real browsers, whose environment reads empty.
            "display": " ".join(
                f"{k}={env[k]}" for k in ("DISPLAY", "WAYLAND_DISPLAY") if env.get(k)
            )
            or None,
            "cdp_port": port or None,
        }
    return found


def walk(root, depth):
    """Directories holding a `Local State`, at most `depth` levels below `root` (None: any depth).

    `root` itself counts. A symlink to a directory, or a directory on another
    filesystem, is looked at but not descended into: that finds a relocated
    user-data-dir without following loops or wandering onto other disks.
    """

    def is_user_data_dir(path):
        return os.path.isfile(os.path.join(path, "Local State"))

    try:
        device = os.stat(root).st_dev
    except OSError:
        return
    stack = [(root, 0)]
    while stack:
        path, level = stack.pop()
        if is_user_data_dir(path):
            yield path
            continue  # a user-data-dir holds no further user-data-dirs
        if depth is not None and level >= depth:
            continue
        try:
            entries = list(os.scandir(path))
        except OSError:
            continue  # unreadable: nothing of ours in there
        for e in entries:
            try:
                if e.name in PRUNE or not e.is_dir():
                    continue
                if e.is_symlink() or e.stat().st_dev != device:
                    if is_user_data_dir(e.path):
                        yield e.path
                    continue
            except OSError:
                continue  # vanished underfoot
            stack.append((e.path, level + 1))


def user_data_dirs(running, cache=False, scan=()):
    """Every directory that looks like a Chrome user-data-dir, plus any in use right now."""
    roots = [(config_home(), 1)] + [
        (os.path.join(home(), rel), depth) for rel, depth in SEARCH_ROOTS
    ]
    if cache:
        roots.append((os.path.join(home(), ".cache"), 2))
    roots += [(os.path.abspath(d), None) for d in scan]
    dirs = {os.path.realpath(d) for root, depth in roots for d in walk(root, depth)}
    dirs |= {d for d in running if not d.startswith("?")}
    return sorted(dirs)


def describe(udd, running, errors, deadline=math.inf):
    """One user-data-dir's entry in the report, or None if it is not a browser's.

    Whatever could not be read is appended to `errors`, one entry per file or
    profile, and the rest of the directory is still reported.
    """

    def problem(message):
        errors.append({"user_data_dir": udd, "error": message})

    problems = []
    state = load_json(os.path.join(udd, "Local State"), problems) or {}
    for p in problems:
        problem(p)
    cache = dig(state, "profile", "info_cache")
    if not isinstance(cache, dict) or not cache:
        # A headless browser writes no info_cache but still has profile
        # directories. An Electron app keeps Preferences at the top instead.
        cache = {
            os.path.basename(os.path.dirname(p)): {}
            for pattern in ("Default", "Profile *")
            for p in glob.glob(os.path.join(glob.escape(udd), pattern, "Preferences"))
        }
    if not cache:
        return None  # an Electron app, or not a browser profile directory
    open_profiles = dig(state, "profile", "last_active_profiles")
    if not isinstance(open_profiles, list):
        open_profiles = []
    browser = running.get(udd)
    profiles = []
    for dirname, info in sorted(cache.items()):
        # The name is joined to the path: one that leads elsewhere would
        # report another directory's profile as this one's.
        if "/" in dirname or dirname in ("", ".", ".."):
            problem(f"{dirname!r}: not a profile directory name")
        elif not isinstance(info, dict):
            problem(f"{dirname}: its info_cache entry is not an object")
        else:
            try:
                profile = describe_profile(udd, dirname, info, problem, deadline)
            except Exception as e:  # noqa: BLE001
                # The backstop for a shape nobody thought of: it costs this
                # profile, not its neighbours.
                problem(f"{dirname}: {type(e).__name__}: {e}")
                continue
            profile["windows_open"] = bool(browser) and dirname in open_profiles
            profiles.append(profile)
    store = password_store(
        udd, [p["dir"] for p in profiles if p["exists"]], browser, deadline
    )
    for unreadable in store["unreadable"]:
        problem(f"{unreadable['file']}: {unreadable['error']}")
    return {
        "user_data_dir": udd,
        "running": browser,
        "password_store": store,
        "profiles": profiles,
    }


# --- the password store: which key encrypted this directory's secrets ------------
# Chrome on Linux encrypts cookies, saved passwords and sign-in tokens with
# one of several keys and starts every encrypted value with a three-byte tag
# naming the key (Chromium, components/os_crypt/async/browser/):
#   v10  posix_key_provider.cc: a key built into Chrome, the same on every
#        machine. Used with --password-store=basic, or when no keyring answers.
#   v11  freedesktop_secret_key_provider.cc: a random key kept in the desktop
#        keyring (Secret Service / gnome-libsecret, or KWallet).
#   v12  secret_portal_key_provider.cc: a key derived from a secret handed out
#        by the desktop portal (sandboxed browsers).
# The tags on disk are therefore a record of what really happened, whatever
# flag the browser was started with, and they are there when it is not running.

STORE_BY_TAG = {b"v10": "basic", b"v11": "keyring", b"v12": "portal"}
# What each --password-store= value asks for. Any other value, or no flag,
# lets Chrome pick by desktop environment, so it predicts nothing.
STORE_BY_FLAG = {
    "basic": "basic",
    "gnome-libsecret": "keyring",
    "kwallet": "keyring",
    "kwallet5": "keyring",
    "kwallet6": "keyring",
}
# (file below a profile directory, table, column) holding encrypted values.
ENCRYPTED_COLUMNS = [
    ("Cookies", "cookies", "encrypted_value"),
    ("Network/Cookies", "cookies", "encrypted_value"),
    ("Extension Cookies", "cookies", "encrypted_value"),
    ("Safe Browsing Cookies", "cookies", "encrypted_value"),
    ("Login Data", "logins", "password_value"),
    ("Login Data For Account", "logins", "password_value"),
    ("Web Data", "token_service", "encrypted_token"),
]


QUERY_SECONDS = 2  # for one database; real ones answer in milliseconds
# For all the databases and LevelDB stores of one report together: these
# are files of unknown make, and each has its own limit only.
REPORT_READ_SECONDS = 30
# The values looked at are cookies, passwords and tokens, a few KiB at most.
# With this no single step of a query can be made to build something huge.
MAX_SQL_VALUE = 1 << 20


def password_store_flag(opts):
    """The browser's --password-store= value, or None. `opts` is from parse_cmdline()."""
    # A space separated command line may have run a URL into the value.
    return opts.get("--password-store", "").split(" ")[0] or None


def value_tags(path, table, column, deadline=math.inf):
    """Counter of the stores named by the tags of the non-empty values in one column.

    Values with no known tag are counted as "other"; neither they nor any
    part of them leave this function. The database is opened immutable:
    SQLite then takes no lock, and neither reads nor creates a -journal, -wal
    or -shm file (plain mode=ro does create the last two for a WAL database).
    The price is that a browser writing at this moment can make the read fail
    or miss the newest rows, and rows still only in a -wal file are not seen.

    The file is whatever was found on disk. A query that runs longer than
    QUERY_SECONDS, or past `deadline` (a time.monotonic() value), is
    interrupted: a "table" may be a view built to never end. The clock is
    looked at between the steps of SQLite's virtual machine, so no one step
    may be slow either. Only a plain table's stored column is read: a view
    or a generated column is an expression of its author's choosing, and one
    step of it can take minutes within any limit on sizes. Values are held
    to MAX_SQL_VALUE bytes besides. The answer has at most one row per known
    tag.
    """
    if time.monotonic() > deadline:
        raise TimeoutError(f"not read: {OUT_OF_TIME}")
    deadline = min(deadline, time.monotonic() + QUERY_SECONDS)
    # As bytes: a path that is not UTF-8 cannot be quoted as text.
    uri = "file:" + urllib.parse.quote(os.fsencode(path)) + "?mode=ro&immutable=1"
    con = sqlite3.connect(uri, uri=True)
    known = ", ".join(f"x'{tag.hex()}'" for tag in STORE_BY_TAG)
    try:
        con.set_progress_handler(lambda: time.monotonic() > deadline, 100)
        if hasattr(con, "setlimit"):  # Python 3.11
            con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_SQL_VALUE)
        # Defence in depth: functions and virtual tables that a schema may
        # not use unasked.
        con.execute("PRAGMA trusted_schema=OFF")
        kinds = con.execute(
            "SELECT type FROM sqlite_master WHERE name = ? COLLATE NOCASE", (table,)
        ).fetchall()
        if not kinds:  # in SQLite's own words; a -wal file may explain it
            raise ValueError(f"no such table: {table}")
        if kinds != [("table",)]:
            raise ValueError(f"{table} is a {kinds[0][0]} here, not a table")
        # The last field is 0 for a stored, visible column.
        hidden = [
            row[6]
            for row in con.execute(f"PRAGMA table_xinfo([{table}])")
            if row[1].lower() == column.lower()
        ]
        if hidden and hidden != [0]:
            raise ValueError(f"{table}.{column} is not a stored column here")
        # Names in [brackets], not "quotes": SQLite takes a quoted name it
        # does not know for a string, and would count the rows of a table
        # that has lost the column as untagged instead of failing.
        rows = con.execute(
            f"SELECT CASE WHEN tag IN ({known}) THEN tag ELSE x'' END, COUNT(*)"
            f" FROM (SELECT CAST(substr([{column}], 1, 3) AS BLOB) AS tag"
            f" FROM [{table}] WHERE length([{column}]) > 0) GROUP BY 1"
        ).fetchall()
    finally:
        con.close()
    tags = Counter()
    for tag, count in rows:
        tags[STORE_BY_TAG.get(tag, "other")] += count
    return tags


def password_store(udd, profile_dirs, browser, deadline=math.inf):
    """Which store a user-data-dir's secrets were encrypted with, and what its browser was told.

    flag          the running browser's --password-store= value; None when
                  not running or started without one
    on_disk       "basic", "keyring" or "portal" when every tagged value
                  found names that one store, "mixed" when they name several,
                  None when there are none (nothing is guessed)
    values        how many values name each store, plus "other" (untagged)
    unreadable    [{"file", "error"}] for each database that could not be
                  read; describe() also lists these in the report's "errors"
    wal_unread    the databases that had a non-empty -wal file beside them.
                  A browser that has a database open in WAL mode keeps its
                  newest writes there, and a crash leaves one behind. It is
                  never read (see value_tags()), so the counts may miss
                  values; whether they do cannot be told without reading it
    disagreement  None, or why this directory needs a look: mixed data, or
                  data from another store than the flag asks for

    A database is read once however many names lead to it (profile names
    may be links to one directory), and none is started after `deadline`.
    """
    values, unreadable, wal_unread, seen = Counter(), [], [], set()
    for dirname in profile_dirs:
        for rel, table, column in ENCRYPTED_COLUMNS:
            path = os.path.join(udd, dirname, rel)
            wal = False
            try:
                st = os.stat(path)
                if (st.st_dev, st.st_ino) in seen:
                    continue  # counted already, under another name
                seen.add((st.st_dev, st.st_ino))
                size = st.st_size
                try:
                    wal_stat = os.stat(path + "-wal")
                    wal = stat.S_ISREG(wal_stat.st_mode) and wal_stat.st_size > 0
                except OSError:
                    pass  # no such file: the usual case
                if wal:
                    wal_unread.append(os.path.join(dirname, rel))
                if not size:
                    continue  # created but never written to
                values += value_tags(path, table, column, deadline)
            except FileNotFoundError:
                continue
            except Exception as e:  # noqa: BLE001
                # Whatever the file turned out to be, it costs only itself.
                error = f"{type(e).__name__}: {e}"
                if wal:
                    # Typically "no such table": it is in the -wal file so far.
                    error += (
                        " (there is a non-empty -wal file beside it, which is"
                        " not read: a browser's newest writes are only there)"
                    )
                unreadable.append({"file": os.path.join(dirname, rel), "error": error})
    stores = sorted(s for s in set(STORE_BY_TAG.values()) if values[s])
    on_disk = None if not stores else stores[0] if len(stores) == 1 else "mixed"
    flag = browser.get("password_store") if browser else None
    wanted = STORE_BY_FLAG.get(flag)
    counts = ", ".join(f"{values[s]} {s}" for s in stores)
    if on_disk == "mixed":
        disagreement = f"values on disk are from more than one store ({counts})"
    elif on_disk and wanted and on_disk != wanted:
        disagreement = (
            f"values on disk are {on_disk} but the browser is running"
            f" with --password-store={flag}"
        )
    else:
        disagreement = None
    return {
        "flag": flag,
        "on_disk": on_disk,
        "values": {
            s: values[s] for s in [*sorted(set(STORE_BY_TAG.values())), "other"]
        },
        "unreadable": unreadable,
        "wal_unread": wal_unread,
        "disagreement": disagreement,
    }


def password_store_cell(store):
    """One table cell for password_store()'s result."""
    disk, flag = store["on_disk"], store["flag"]
    if disk == "mixed":
        cell = "MIXED " + " ".join(
            f"{s} {n}" for s, n in store["values"].items() if n and s != "other"
        )
    else:
        cell = disk or ("? (unreadable)" if store["unreadable"] else "?")
    if flag and store["disagreement"] and disk != "mixed":
        cell += f" BUT flag {flag}"
    elif flag and flag != disk:
        cell += f" (flag {flag})"
    return cell


def password_store_notes(report):
    """A line under the tables for each directory whose password store needs a look."""
    notes = []
    for d in report["user_data_dirs"]:
        store = d["password_store"]
        if store["disagreement"]:
            notes.append(
                f"Password store of {d['user_data_dir']}: {store['disagreement']}."
            )
        if store["wal_unread"]:
            notes.append(
                f"Password store of {d['user_data_dir']}: {len(store['wal_unread'])}"
                " database(s) have a non-empty -wal file beside them, which is not"
                " read: the newest values may be missing from the counts (see --json)."
            )
    return notes


def describe_profile(udd, dirname, info, problem, deadline=math.inf):
    path = os.path.join(udd, dirname)
    problems = []
    prefs = load_json(os.path.join(path, "Preferences"), problems)
    signed_in = text(info.get("user_name"))
    if not signed_in:
        sync_on = None
    elif prefs is None:  # fall back to Local State's copy of the consent bit
        sync_on = bool(info.get("is_consented_primary_account"))
    else:
        sync_on = bool(
            dig(prefs, "google", "services", "consented_to_sync")
            and dig(prefs, "sync", "has_setup_completed")
        )
    accounts = dig(prefs, "account_info")
    exists = os.path.isdir(path)
    extension = (
        extension_state(path, prefs, problems, deadline)
        if exists
        else {"installed": False}
    )
    for p in problems:
        problem(f"{dirname}/{p}")
    return {
        "dir": dirname,
        "name": text(info.get("name")),
        "exists": exists,
        "chrome_signin": signed_in,
        "sync": sync_on,
        "web_accounts": [
            a["email"]
            for a in (accounts if isinstance(accounts, list) else [])
            if isinstance(a, dict) and text(a.get("email"))
        ],
        "windows_open": False,  # filled in by describe()
        "claude_extension": extension,
    }


# --- the SingletonLock ---------------------------------------------------------
# Chrome marks a user-data-dir as in use with a symbolic link in it named
# SingletonLock, whose target is not a path but the text "<hostname>-<pid>" of
# the browser process (ProcessSingleton::Create in Chromium's
# chrome/browser/process_singleton_posix.cc). Chrome removes it on a clean exit;
# a crash leaves it behind. This only ever reads it.


def open_files(proc):
    """What each file descriptor of the process at /proc/<pid> `proc` is open on.

    None if they cannot be listed, which is the case for another user's
    process: that is "cannot tell", not "nothing open".
    """
    try:
        names = os.listdir(os.path.join(proc, "fd"))
    except OSError:
        return None
    files = []
    for name in names:
        try:
            files.append(os.readlink(os.path.join(proc, "fd", name)))
        except OSError:
            continue  # closed underfoot
    return files


def owner(path):
    """The uid that owns `path` itself (a link, not what it points to), or None."""
    try:
        return os.lstat(path).st_uid
    except OSError:
        return None


def exited(proc):
    """Whether the process at /proc/<pid> `proc` is gone or is a zombie.

    A zombie keeps its pid until its parent collects it, and holds nothing.
    A process whose first thread has exited while others run looks the same
    in `stat`, and is very much alive: it still has its threads listed.
    """
    try:
        with open(proc + "/stat", "rb") as f:
            if f.read().rpartition(b")")[2].split()[:1] != [b"Z"]:
                return False
    except FileNotFoundError:
        return True
    except OSError:
        return False  # there, and not ours to read
    try:
        return len(os.listdir(proc + "/task")) <= 1
    except OSError:
        return True


def namespaced_holder(pid, udd, proc_root):
    """The pid here of a process that is `pid` inside a pid namespace of its
    own and has files open under `udd`, or None.

    A browser in a sandbox (flatpak) writes its inner pid in the lock. When
    running_browsers() did not connect that browser with this directory, the
    number names nothing here, or some unrelated process.
    """
    for status in glob.glob(os.path.join(proc_root, "[0-9]*", "status")):
        try:
            with open(status, errors="replace") as f:
                inner = [
                    p
                    for line in f
                    if line.startswith("NSpid:")
                    for p in line.split()[2:]
                ]
        except OSError:
            continue  # exited, or not ours to read
        if str(pid) in inner:
            files = open_files(os.path.dirname(status)) or []
            if any(f.startswith(udd + os.sep) for f in files):
                return int(os.path.basename(os.path.dirname(status)))
    return None


def singleton_lock(udd, browser, proc_root="/proc", hostname=None):
    """What `udd`/SingletonLock says, judged against `browser`, the entry
    running_browsers() has for this directory (None: no browser found on it).

    state      "none"        no lock, and no browser on the directory or
                             only a headless shell, which takes none
               "live"        names this host and the browser on the directory
               "held"        names this host and a running process that was
                             not recognised as the directory's browser, and
                             either has files open in the directory (a
                             Chromium-based browser under another name, say;
                             this is a hint, any program with a file open
                             there qualifies), or could not be inspected
                             although it belongs to the lock's owner, or is
                             that pid only inside its own pid namespace; no
                             browser found on the directory
               "stale"       names this host and a pid that is not running
                             (or is a zombie), or is running and seen not to
                             be using this directory, or belongs to another
                             user than the lock (pids are reused); no browser
                             on the directory
               "other_host"  names another hostname, so its pid means nothing
                             here: a shared or copied home directory, or a
                             browser in a container with its own hostname
               "missing"     a browser that takes a lock is running on the
                             directory, and there is none
               "mismatch"    a browser is running on the directory, and the
                             lock names this host but some other pid (the
                             detail says what that pid is doing)
               "malformed"   not a symbolic link, or not <hostname>-<pid>
               "unreadable"  could not be read
    target     the link's text, None when there is no link to read
    hostname, pid  parsed from it (None when it does not parse)
    pid_alive  whether that pid is a process under `proc_root` that has not
               exited; None when not judged
    detail     one sentence for a person, None for "none" and "live"
    """
    out = dict.fromkeys(("state", "target", "hostname", "pid", "pid_alive", "detail"))

    def result(state, detail=None, **more):
        return {**out, "state": state, "detail": detail, **more}

    if browser and not os.path.lexists(os.path.join(proc_root, str(browser["pid"]))):
        browser = None  # it exited after the running browsers were listed
    path = os.path.join(udd, "SingletonLock")
    try:
        lock_stat = os.lstat(path)
        if not stat.S_ISLNK(lock_stat.st_mode):
            return result("malformed", "it is not a symbolic link")
        target = os.readlink(path)
    except FileNotFoundError:
        if browser and os.path.basename(browser["exe"]) not in HEADLESS_SHELL_EXES:
            return result(
                "missing", f"browser pid {browser['pid']} is running without one"
            )
        return result("none")
    except OSError as e:
        return result("unreadable", f"{type(e).__name__}: {e.strerror or e}")
    # A link target is bytes; keep whatever is in it printable.
    out["target"] = target = os.fsencode(target).decode("utf-8", "replace")
    # Chrome splits at the last "-" as well: hostnames contain hyphens.
    host, _, pid = target.rpartition("-")
    if not (host and pid.isascii() and pid.isdigit() and int(pid)):
        return result("malformed", f"{target!r} is not <hostname>-<pid>")
    pid = int(pid)
    out.update(hostname=host, pid=pid)
    if host != (hostname or socket.gethostname()):
        return result(
            "other_host",
            f"it names {target}, a process on another host, so whether it is "
            "still running cannot be told from here",
        )
    # A browser in its own pid namespace (flatpak) writes the pid it has in
    # there. The kernel lists a process's pid in every namespace, outermost
    # first, so the lock may name any of them.
    pids = set()
    if browser:
        pids.add(browser["pid"])
        try:
            with open(os.path.join(proc_root, str(browser["pid"]), "status")) as f:
                for line in f:
                    if line.startswith("NSpid:"):
                        pids |= {int(p) for p in line.split()[1:]}
        except (OSError, ValueError):
            pass  # exited, or not ours to read
    if pid in pids:
        return result("live", pid_alive=True)
    holder = os.path.join(proc_root, str(pid))
    alive = os.path.lexists(holder) and not exited(holder)
    held = False
    if not alive:
        what = f"pid {pid} is not running"
    else:
        try:
            exe = os.readlink(holder + "/exe")
        except OSError:
            exe = "another process"
        # running_browsers() knows a browser by its executable's name and has
        # to work out its directory. Before calling a running pid's lock stale,
        # ask the kernel whether that process has this directory in use.
        # A child (--type=) of some browser is never the holder.
        try:
            with open(holder + "/cmdline", "rb") as f:
                in_use = parse_cmdline(f.read().decode("utf-8", "replace"))[0]
        except (OSError, ValueError):
            in_use = False  # exited, or not ours to read
        files = open_files(holder)
        if files is None and exited(holder):
            alive = False  # it went while being looked at
            what = f"pid {pid} is not running"
        elif files is None and owner(holder) not in (None, lock_stat.st_uid):
            # The usual case of a pid that cannot be inspected: after a
            # reboot an old lock's number belongs to some system process.
            what = (
                f"pid {pid} is another user's process, which cannot have made this lock"
            )
        elif files is None:
            # Staleness is a claim about that process; without a look at it
            # there is nothing to base the claim on.
            held = True
            what = f"pid {pid} is running but could not be inspected"
        elif in_use and any(f.startswith(udd + os.sep) for f in files):
            held = True
            what = (
                f"pid {pid} ({exe}) has files open in this directory but was "
                "not recognised as its browser"
            )
        else:
            what = f"pid {pid} is {exe}, which is not using this directory"
    if browser:
        return result(
            "mismatch",
            f"it names {target}, but the browser on this directory is pid "
            f"{browser['pid']} and {what}",
            pid_alive=alive,
        )
    if not held:
        outer = namespaced_holder(pid, udd, proc_root)
        if outer:
            return result(
                "held",
                f"it names {target}, which is pid {outer} as seen inside its own "
                "pid namespace, and that process has files open in this "
                "directory but was not recognised as its browser",
                pid_alive=True,
            )
    return result(
        "held" if held else "stale", f"it names {target}, and {what}", pid_alive=alive
    )


# What the running column says about a lock; nothing for "none" and "live".
LOCK_FLAGS = {
    "held": "lock held",
    "stale": "STALE LOCK",
    "other_host": "lock: other host",
    "missing": "NO LOCK",
    "mismatch": "LOCK MISMATCH",
    "malformed": "lock malformed",
    "unreadable": "lock unreadable",
}
LOCK_NOTES = {
    "held": "SingletonLock is held: {detail}.",
    "stale": "SingletonLock is stale: {detail}.",
    "other_host": "SingletonLock is from another host: {detail}.",
    "missing": "no SingletonLock: {detail}.",
    "mismatch": "SingletonLock does not match the running browser: {detail}.",
    "malformed": "SingletonLock is malformed: {detail}.",
    "unreadable": "SingletonLock could not be read: {detail}.",
}


def lock_notes(report):
    """The lines under the tables about locks that are anything but normal.

    One line for each such user-data-dir, except that stale locks, which
    every browser that did not exit cleanly leaves behind, are counted in a
    single line once there is more than one: the running column already says
    which directories they are, and --json has what each one names. A
    directory with no row in the table (none of its profiles is on disk)
    has no running column to say so, and keeps its own line.
    """
    notes, counted = [], 0
    for d in report["user_data_dirs"]:
        lock = d.get("singleton_lock") or {}
        if lock.get("state") in LOCK_NOTES:
            udd = d["user_data_dir"]
            if udd == home() or udd.startswith(home() + os.sep):
                udd = "~" + udd[len(home()) :]
            line = f"{udd}: " + LOCK_NOTES[lock["state"]].format(**lock)
            in_table = any(p.get("exists") for p in d.get("profiles", ()))
            countable = lock["state"] == "stale" and in_table
            counted += countable
            notes.append((countable, line))
    if counted < 2:
        return [line for _, line in notes]
    summary = (
        f"{counted} user-data-dirs have a stale SingletonLock (STALE LOCK "
        "above): each names a process on this host that is gone or is not "
        "using that directory (see --json)."
    )
    return [line for countable, line in notes if not countable] + [summary]


# --- the Claude in Chrome extension ------------------------------------------


def extension_state(profile_path, prefs, problems, deadline=math.inf):
    """What Chrome and the extension itself record about Claude in Chrome in one profile.

    `prefs` is the profile's Preferences as already loaded (or None).
    """
    entry = dig(prefs, "extensions", "settings", EXTENSION_ID) or dig(
        load_json(os.path.join(profile_path, "Secure Preferences"), problems),
        "extensions",
        "settings",
        EXTENSION_ID,
    )
    if not isinstance(entry, dict):
        return {"installed": False}
    # A list now, a bitmask in older Chrome; empty or 0 either way when enabled.
    reasons = entry.get("disable_reasons") or []
    out = {
        "installed": True,
        "version": text(dig(entry, "manifest", "version"))
        or (text(entry.get("path")) or "").rpartition("/")[2].split("_")[0]
        or None,
        "enabled": not reasons and entry.get("state", 1) == 1,
        "disable_reasons": plain(reasons),
    }
    store = os.path.join(profile_path, "Local Extension Settings", EXTENSION_ID)
    if not os.path.isdir(store):
        return out

    def value(key):
        try:
            return json.loads(storage[key])
        except (KeyError, ValueError):
            return None

    storage = leveldb_dict(store, problems, "Local Extension Settings", deadline)
    failure = value(b"lastAuthFailureReason")
    uuid, org = value(b"accountUuid"), value(b"tokenOrg")
    out.update(
        {
            "account_uuid": uuid if isinstance(uuid, str) else None,
            "org_uuid": text(org.get("uuid")) if isinstance(org, dict) else None,
            "signed_in": b"tokenScope" in storage and not failure,
            "auth_failure": plain(failure),
            "browser_name": text(value(b"bridgeDisplayName"))
            or text(value(b"bridgeDefaultDisplayName")),
            "device_id": text(value(b"bridgeDeviceId")),
        }
    )
    return out


# An "email"/"email_address"/"emailAddress" key, then its value. The store is
# V8-serialised, not JSON: a few tag and length bytes separate key and value.
EMAIL = re.compile(
    rb"email(?:_address|Address)?[^A-Za-z0-9]{1,8}?([A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)"
)


def emails_for(uuids, profile_paths, problems, deadline=math.inf):
    """{account uuid: (email, where it was found)} for as many of `uuids` as this machine can name.

    ~/.claude.json states its pair outright. The site-data match is a best
    guess: the email nearest to the UUID, by majority over every copy found.
    """
    found = {}
    account = dig(
        load_json(os.path.join(home(), ".claude.json"), problems), "oauthAccount"
    )
    known, email = text(dig(account, "accountUuid")), text(dig(account, "emailAddress"))
    if known in uuids and email:
        found[known] = (email, "~/.claude.json")
    # claude.ai caches the signed-in account as JSON-like records in IndexedDB.
    # Count which email sits closest to each UUID across every profile's copy.
    votes = {u: Counter() for u in uuids if u not in found}
    needles = {u: u.encode() for u in votes}
    for profile_path in profile_paths if votes else ():
        idb = os.path.join(
            profile_path, "IndexedDB", "https_claude.ai_0.indexeddb.leveldb"
        )
        if not os.path.isdir(idb):
            continue
        for _, _, _, blob in leveldb_entries(idb, problems, tilde(idb), deadline):
            for data in (
                (blob, blob.replace(b"\0", b"")) if b"@\0" in blob else (blob,)
            ):  # UTF-16 strings too
                for uuid, needle in needles.items():
                    at = data.find(needle)
                    while at != -1:
                        start = max(0, at - 600)
                        near = min(
                            EMAIL.finditer(data[start : at + 600]),
                            key=lambda m: abs(m.start() - (at - start)),
                            default=None,
                        )
                        if near:
                            email = near.group(1)
                            # The string's length byte comes just before it,
                            # and for some lengths is itself a character an
                            # address may start with ("-" is 45, "2" is 50).
                            if email[0] == len(email) - 1:
                                email = email[1:]
                            votes[uuid][email.decode()] += 1
                        at = data.find(needle, at + 1)
    for uuid, counter in votes.items():
        if counter:
            found[uuid] = (counter.most_common(1)[0][0], "claude.ai site data")
    return found


def collect(cache=False, scan=()):
    running = running_browsers()
    dirs, errors = [], []
    for d in scan:
        if not os.path.isdir(d):
            errors.append(
                {"user_data_dir": None, "error": f"--scan {d}: not a directory"}
            )
    found = user_data_dirs(running, cache, scan)
    # The clock starts after the search: a slow --scan is the user's own.
    deadline = time.monotonic() + REPORT_READ_SECONDS
    for udd in found:
        # Chrome's files are read as found, whatever shape they are in. One
        # directory this cannot make sense of must not cost the whole report.
        try:
            d = describe(udd, running, errors, deadline)
        except Exception as e:  # noqa: BLE001
            errors.append({"user_data_dir": udd, "error": f"{type(e).__name__}: {e}"})
            continue
        if d:
            try:
                d["singleton_lock"] = singleton_lock(udd, running.get(udd))
            except Exception as e:  # noqa: BLE001
                # The lock is one fact about the directory; the rest stands.
                d["singleton_lock"] = {
                    **dict.fromkeys(("target", "hostname", "pid", "pid_alive")),
                    "state": "unreadable",
                    "detail": f"{type(e).__name__}: {e}",
                }
            dirs.append(d)
    exts = [p["claude_extension"] for d in dirs for p in d["profiles"]]
    problems = []
    try:
        emails = emails_for(
            {e["account_uuid"] for e in exts if e.get("account_uuid")},
            [
                os.path.join(d["user_data_dir"], p["dir"])
                for d in dirs
                for p in d["profiles"]
                if p["exists"]
            ],
            problems,
            deadline,
        )
    except Exception as e:  # noqa: BLE001
        emails = {}
        problems.append(f"email lookup: {type(e).__name__}: {e}")
    errors += [{"user_data_dir": None, "error": p} for p in problems]
    for e in exts:
        if e["installed"]:
            e["account_email"], e["email_source"] = emails.get(
                e.get("account_uuid"), (None, None)
            )
    # Only what made it into the report: a running browser whose directory
    # could not be read at all still has to be listed somewhere.
    known = {d["user_data_dir"] for d in dirs}
    return {
        "user_data_dirs": dirs,
        "errors": errors,
        "unmatched_running": {u: b for u, b in running.items() if u not in known},
    }


# --- output --------------------------------------------------------------------


def rows_for(report, web_logins):
    """(header, [[row, ...] per user-data-dir], number of stale profiles left out)."""
    header = [
        "user-data-dir",
        "profile",
        "name",
        "running",
        "windows",
        "chrome login",
        "sync",
        "claude ext",
        "enabled",
        "signed in",
        "claude account",
        "pw store",
    ]
    if web_logins:
        header.append("web logins")
    groups, stale = [], 0
    for d in report["user_data_dirs"]:
        b = d["running"]
        run = (
            (f"pid {b['pid']}" + (f" cdp {b['cdp_port']}" if b["cdp_port"] else ""))
            if b
            else "no"
        )
        flag = LOCK_FLAGS.get((d.get("singleton_lock") or {}).get("state"))
        if flag:
            run += f", {flag}"
        udd = d["user_data_dir"]
        if udd == home() or udd.startswith(home() + os.sep):
            udd = "~" + udd[len(home()) :]
        group = []
        for p in d["profiles"]:
            if not p["exists"]:
                stale += 1
                continue
            e = p["claude_extension"]
            uuid = e.get("account_uuid")
            email = e.get("account_email")
            if email and e.get("email_source") != "~/.claude.json":
                email = GUESS + email
            row = [
                udd,
                p["dir"],
                p["name"] or "",
                run,
                ("open" if p["windows_open"] else "-") if b else "",
                p["chrome_signin"] or "-",
                {True: "on", False: "off", None: "-"}[p["sync"]],
                (e.get("version") or "?") if e["installed"] else "-",
                ""
                if not e["installed"]
                else "yes"
                if e["enabled"]
                else f"NO {e['disable_reasons']}",
                ""
                if not uuid
                else "yes"
                if e["signed_in"]
                else f"no ({e['auth_failure'] or 'no token'})",
                "" if not uuid else email or f"? ({uuid[:8]})",
                password_store_cell(d["password_store"]),
            ]
            if web_logins:
                row.append(", ".join(p["web_accounts"]) or "-")
            group.append([clean(cell) for cell in row])
        if group:
            groups.append(group)
    return header, groups, stale


GUESS = "~"  # before a Claude account that was matched, not read outright


def clean(cell):
    """`cell` as one line that any terminal or pipe can take.

    A control character (a newline or escape in a profile name) becomes a
    space. A lone surrogate, which is what a file name that is not UTF-8 or a
    half pair in JSON turns into and which cannot be encoded, becomes "?".
    """
    return "".join(
        " " if (kind := unicodedata.category(c)) == "Cc" else "?" if kind == "Cs" else c
        for c in str(cell)
    )


def finite(value):
    """`value` with every NaN and infinity replaced by None.

    Chrome's files, as Python reads them, may hold both; JSON may not.
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: finite(v) for k, v in value.items()}
    if isinstance(value, list):
        return [finite(v) for v in value]
    return value


def width(cell):
    """Terminal columns `cell` occupies: wide CJK counts two; combining marks,
    joiners and variation selectors none."""
    return sum(
        0
        if unicodedata.category(c) in ("Mn", "Me", "Cf")
        else 2
        if unicodedata.east_asian_width(c) in "WF"
        else 1
        for c in cell
    )


MARKDOWN = re.compile(r"([\\|`*<])")  # what could start a column, code or markup
PER_DIR_COLUMNS = {"user-data-dir", "running", "pw store"}


def print_table(header, groups):
    widths = [
        max(width(r[i]) for r in [header] + [r for g in groups for r in g])
        for i in range(len(header))
    ]

    def rule(left, mid, right):
        print(left + mid.join("─" * (w + 2) for w in widths) + right)

    def line(cells):
        print(
            "│"
            + "│".join(
                " " + c + " " * (w - width(c) + 1) for c, w in zip(cells, widths)
            )
            + "│"
        )

    rule("┌", "┬", "┐")
    line(header)
    for group in groups:
        rule("├", "┼", "┤")
        for n, row in enumerate(group):
            # Name the directory, and what is one per directory, once per group.
            line(
                row
                if n == 0
                else ["" if h in PER_DIR_COLUMNS else c for h, c in zip(header, row)]
            )
    rule("└", "┴", "┘")


def print_markdown(header, groups):
    def line(cells):
        print("| " + " | ".join(c or " " for c in cells) + " |")

    def path(cell):  # as code, unless it holds the character that would end it
        return (
            MARKDOWN.sub(r"\\\1", cell)
            if "`" in cell
            else "`" + cell.replace("|", "\\|") + "`"
        )

    line(header)
    line(["---"] * len(header))
    for group in groups:
        for row in group:
            line([path(row[0]), *(MARKDOWN.sub(r"\\\1", c) for c in row[1:])])


def main():
    summary, _, details = __doc__.partition("\n\n")
    ap = argparse.ArgumentParser(
        description=summary,
        epilog=details,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument(
        "--format",
        choices=("table", "markdown", "json"),
        default="table",
        help="boxed table for a terminal (default), Markdown table, or JSON",
    )
    ap.add_argument(
        "--json",
        action="store_const",
        const="json",
        dest="format",
        help="same as --format json",
    )
    ap.add_argument(
        "--web-logins",
        action="store_true",
        help="add a column of Google accounts signed in on the web",
    )
    ap.add_argument(
        "--cache",
        action="store_true",
        help="also look in ~/.cache (Playwright's throwaway profiles)",
    )
    ap.add_argument(
        "--scan",
        action="append",
        default=[],
        metavar="DIR",
        help="also walk DIR to any depth, staying on its filesystem (repeatable)",
    )
    args = ap.parse_args()

    report = collect(args.cache, args.scan)
    if args.format == "json":
        json.dump(finite(report), sys.stdout, indent=2, allow_nan=False)
        print()
        return
    header, groups, stale = rows_for(report, args.web_logins)
    (print_table if args.format == "table" else print_markdown)(header, groups)
    notes = []
    if stale:
        notes.append(
            f"{stale} profile(s) listed in a Local State but missing on disk were left out (see --json)."
        )
    if any(
        p["claude_extension"].get("account_email")
        and p["claude_extension"].get("email_source") != "~/.claude.json"
        for d in report["user_data_dirs"]
        for p in d["profiles"]
        if p["exists"]
    ):
        notes.append(
            f"{GUESS} before a Claude account: matched from claude.ai site data, a best guess."
        )
    notes += password_store_notes(report)
    notes += lock_notes(report)
    for e in report["errors"]:
        where = f"{e['user_data_dir']}: " if e["user_data_dir"] else ""
        notes.append(f"Could not read {where}{e['error']}")
    for u, b in report["unmatched_running"].items():
        notes.append(
            f"Running Chrome with no readable profile list: pid {b['pid']} {u}"
        )
    for d in report["user_data_dirs"]:
        if d["running"] and not any(p["exists"] for p in d["profiles"]):
            notes.append(
                "Running Chrome with no readable profile: "
                f"pid {d['running']['pid']} {d['user_data_dir']}"
            )
    if notes:
        print()
        # Notes quote paths, profile names and error text: all as found on disk.
        print("\n".join(clean(note) for note in notes))


if __name__ == "__main__":
    main()
