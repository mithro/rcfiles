#!/usr/bin/env python3
"""Tests for chrome-profiles.py.

Self-contained / stdlib-only to match the script it tests -- run with:
    uv run python bin/test_chrome_profiles.py
Exits non-zero if any case fails; prints one line per case.

Everything runs against a fake $HOME and a fake /proc built in a temporary
directory inside the repository's tmp/, so no real profile is read. The
LevelDB stores are mostly written here as write-ahead logs, the one on-disk
form that needs no compression or index to produce; test_leveldb also builds
a minimal table, plain and Snappy-wrapped.
"""

import contextlib
import glob
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def _load():
    spec = importlib.util.spec_from_file_location(
        "chrome_profiles", os.path.join(HERE, "chrome-profiles.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cp = _load()
FAILED = []
UUID_A = "11111111-2222-3333-4444-555555555555"
UUID_B = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
SECRET = "SECRET-SENTINEL"  # stands in for every token the extension stores


def check(name, got, want):
    ok = got == want
    print(f"{'ok  ' if ok else 'FAIL'} {name}")
    if not ok:
        print(f"       got:  {got!r}\n       want: {want!r}")
        FAILED.append(name)


def varint(n):
    out = bytearray()
    while n >= 0x80:
        out.append(n & 0x7F | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def log_file(entries, sequence=1):
    """A LevelDB .log holding one write batch: {key: value, or None for a deletion}."""
    batch = struct.pack("<QI", sequence, len(entries))
    for key, value in entries.items():
        batch += (
            b"\x00" + varint(len(key)) + key
            if value is None
            else b"\x01" + varint(len(key)) + key + varint(len(value)) + value
        )
    return (
        b"\0\0\0\0" + struct.pack("<HB", len(batch), 1) + batch
    )  # crc (unchecked), length, FULL


def write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(content, bytes) else "w") as f:
        f.write(content if isinstance(content, (bytes, str)) else json.dumps(content))


def user_data_dir(path, profiles, last_active=()):
    """profiles: {dir: (info_cache entry, Preferences or None for a missing directory)}."""
    write(
        os.path.join(path, "Local State"),
        {
            "profile": {
                "info_cache": {d: info for d, (info, _) in profiles.items()},
                "last_active_profiles": list(last_active),
            }
        },
    )
    for d, (_, prefs) in profiles.items():
        if prefs is not None:
            write(os.path.join(path, d, "Preferences"), prefs)


def extension(**entry):
    return {
        "extensions": {
            "settings": {cp.EXTENSION_ID: {"manifest": {"version": "1.2.3"}, **entry}}
        }
    }


def storage(profile, **values):
    write(
        os.path.join(
            profile, "Local Extension Settings", cp.EXTENSION_ID, "000003.log"
        ),
        log_file({k.encode(): json.dumps(v).encode() for k, v in values.items()}),
    )


def run(*argv):
    """What main() prints for these arguments."""
    text = io.StringIO()
    with contextlib.redirect_stdout(text):
        sys.argv = ["chrome-profiles.py", *argv]
        cp.main()
    # A StringIO takes anything; a terminal or a pipe has to encode it.
    text.getvalue().encode("utf-8")
    return text.getvalue()


@contextlib.contextmanager
def fake_home(running=None):
    """A fresh $HOME; cp.running_browsers answers `running` unless that is None."""
    home = tempfile.mkdtemp(dir=TMP)
    saved = {k: os.environ.get(k) for k in ("HOME", "XDG_CONFIG_HOME")}
    os.environ["HOME"] = home
    os.environ.pop("XDG_CONFIG_HOME", None)
    real = cp.running_browsers
    if running is not None:
        cp.running_browsers = lambda: running
    try:
        yield home
    finally:
        cp.running_browsers = real
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def process(proc, pid, exe, cmdline, cwd=None, start=None):
    """One entry of a fake /proc. `start` writes a stat file with that start time."""
    os.makedirs(os.path.join(proc, pid))
    os.symlink(exe, os.path.join(proc, pid, "exe"))
    if cwd:
        os.symlink(cwd, os.path.join(proc, pid, "cwd"))
    write(os.path.join(proc, pid, "cmdline"), cmdline)
    # Empty, as a real browser's is: rewriting its command line overwrites it.
    write(os.path.join(proc, pid, "environ"), "")
    if start is not None:
        # The name may hold spaces and brackets; the start time is field 22.
        write(
            os.path.join(proc, pid, "stat"),
            f"{pid} (chrome (x) y) S " + "0 " * 18 + f"{start} 0 0\n",
        )


def test_hostile():
    """Files in shapes Chrome would not write must cost one entry, not the report."""
    try:
        cp.varint(b"\xff" * 4000, 0)
        got = "no error"
    except ValueError:
        got = "ValueError"
    except IndexError:
        got = "IndexError"
    check("varint: an endless run of continuation bytes is refused", got, "ValueError")

    with fake_home(running={}) as home:
        config = os.path.join(home, ".config")
        write(
            os.path.join(config, "typed", "Local State"),
            {
                "profile": {
                    "info_cache": {"Default": {"name": "n", "user_name": 5}},
                    "last_active_profiles": 7,
                }
            },
        )
        write(
            os.path.join(config, "typed", "Default", "Preferences"),
            {
                "google": None,
                "sync": [],
                "account_info": [{"email": 7}, "x", {"email": "w@example.invalid"}],
                "extensions": {
                    "settings": {
                        cp.EXTENSION_ID: {
                            "manifest": None,
                            "path": 3,
                            # Chrome's JSON may hold these; strict JSON may not.
                            "disable_reasons": [float("inf"), float("nan")],
                        }
                    }
                },
            },
        )
        user_data_dir(
            os.path.join(config, "mixed"),
            {
                "Default": ({"name": "good"}, {}),
                "Profile 1": ({"name": "bad prefs"}, '{"truncated": '),
                "Profile 2": (None, {}),
                "../typed/Default": ({"name": "escape"}, None),
                "Profile 3": ({"name": "line\nbreak \x1b[31m|`x`"}, {}),
                # A lone surrogate is valid JSON and cannot be encoded as UTF-8.
                "Profile 4": ({"name": "half " + chr(0xD800) + " pair"}, {}),
                "Evil\x1b[31m\nFAKE LINE": (None, None),
            },
        )
        write(
            os.path.join(config, "mixed", "Default", "Secure Preferences"),
            '{"extensions": ',
        )
        # A directory name that is not UTF-8 reaches Python as surrogates too.
        user_data_dir(
            os.path.join(os.fsencode(config), b"caf\xe9").decode(
                "utf-8", "surrogateescape"
            ),
            {"Default": ({"name": "latin-1 dir"}, {})},
        )
        write(os.path.join(config, "corrupt", "Local State"), '{"profile": {"info_')
        write(os.path.join(config, "corrupt", "Default", "Preferences"), {})
        # Values that are copied into the report, nested deeper than Python
        # will recurse and (the extension's own) not a simple value at all.
        deep = os.path.join(config, "deep")
        write(os.path.join(deep, "Local State"), {})
        write(
            os.path.join(deep, "Default", "Preferences"),
            json.dumps(extension(disable_reasons="NESTED")).replace(
                '"NESTED"', "[" * 3000 + "]" * 3000
            ),
        )
        storage(
            os.path.join(deep, "Default"),
            lastAuthFailureReason={"a": ["b" * 1000] * 50},
            tokenOrg={"uuid": [[["x"]]]},
        )
        # LevelDB stores with one good file and one that is not LevelDB.
        ldb = os.path.join(config, "ldb", "Default")
        user_data_dir(os.path.join(config, "ldb"), {"Default": ({}, extension())})
        storage(ldb, accountUuid=UUID_A, tokenScope="x")
        idb = os.path.join(ldb, "IndexedDB", "https_claude.ai_0.indexeddb.leveldb")
        for store in (
            os.path.join(ldb, "Local Extension Settings", cp.EXTENSION_ID),
            idb,
        ):
            write(os.path.join(store, "000009.ldb"), b"not a table at all" * 10)
        fine = {}
        for label, claude_json in (
            ("oauthAccount is a string", {"oauthAccount": "x"}),
            ("accountUuid is a list", {"oauthAccount": {"accountUuid": [1]}}),
            ("not JSON", "{"),
        ):
            write(os.path.join(home, ".claude.json"), claude_json)
            try:
                report = cp.collect()
                table = run("--web-logins")
                markdown = run("--format", "markdown", "--web-logins")
                fine[label] = True
            except Exception as e:  # noqa: BLE001
                fine[label] = f"{type(e).__name__}: {e}"
        check(
            "hostile: no shape of ~/.claude.json or of a profile stops any format",
            fine,
            dict.fromkeys(fine, True),
        )
        dirs = {
            d["user_data_dir"].replace(home, "~"): {p["dir"]: p for p in d["profiles"]}
            for d in report["user_data_dirs"]
        }
        errors = sorted(
            f"{(e['user_data_dir'] or '-').replace(home, '~')}: {e['error']}".split(
                ": "
            )[:2]
            for e in report["errors"]
        )
        bad_idb = (
            "~/.config/ldb/Default/IndexedDB/"
            "https_claude.ai_0.indexeddb.leveldb/000009.ldb"
        )
        scan_out = run("--scan", os.path.join(home, "nope"))
        as_json = run("--json")
        typed = dirs["~/.config/typed"]["Default"]
        check(
            "hostile: wrong-typed sign-in, web login and version are dropped",
            (
                typed["chrome_signin"],
                typed["web_accounts"],
                typed["windows_open"],
                typed["claude_extension"].get("version"),
            ),
            (None, ["w@example.invalid"], False, None),
        )
        check(
            "hostile: one bad profile does not cost its directory's other profiles",
            sorted(dirs["~/.config/mixed"]),
            ["Default", "Profile 1", "Profile 3", "Profile 4"],
        )
        check(
            "hostile: each file that could not be read is named in errors",
            errors,
            [
                ["-", ".claude.json"],
                ["-", bad_idb],
                ["~/.config/corrupt", "Local State"],
                ["~/.config/ldb", "Default/Local Extension Settings/000009.ldb"],
                ["~/.config/mixed", "'../typed/Default'"],
                ["~/.config/mixed", "Default/Secure Preferences"],
                ["~/.config/mixed", "Evil\x1b[31m\nFAKE LINE"],
                ["~/.config/mixed", "Profile 1/Preferences"],
                ["~/.config/mixed", "Profile 2"],
            ],
        )
        deep_ext = dirs["~/.config/deep"]["Default"]["claude_extension"]
        check(
            "hostile: a value nested 3000 deep is cut down, and every format still prints",
            (
                deep_ext["enabled"],
                deep_ext["disable_reasons"],
                deep_ext["auth_failure"],
                deep_ext["org_uuid"],
                json.loads(as_json)["user_data_dirs"] != [],
                max(len(line) for line in table.splitlines()) < 2000,
            ),
            (False, ["?"], "?", None, True, True),
        )
        check(
            "plain: scalars stay, strings and lists are cut, containers inside are '?'",
            cp.plain([1, None, True, "x" * 300, [2], {"a": 1}, *range(20)]),
            [1, None, True, "x" * 200, "?", "?", *range(10)],
        )
        limit, cp.MAX_JSON_FILE = cp.MAX_JSON_FILE, 10
        try:
            got = (
                cp.load_json(
                    os.path.join(config, "deep", "Default", "Preferences"),
                    problems := [],
                ),
                problems,
            )
        finally:
            cp.MAX_JSON_FILE = limit
        check(
            "hostile: a JSON file far larger than Chrome writes is not read",
            (got[0], [p.split(": ")[:2] for p in got[1]]),
            (None, [["Preferences", "ValueError"]]),
        )
        check(
            "hostile: a store with an unreadable file still gives what the others hold",
            dirs["~/.config/ldb"]["Default"]["claude_extension"]["account_uuid"],
            UUID_A,
        )
        check(
            "hostile: an unreadable LevelDB file is noted under the table too",
            sorted(
                n.replace(home, "~").split(": ")[:2]
                for n in table.split("\n\n", 1)[1].splitlines()
                if "000009.ldb" in n
            ),
            [
                [
                    "Could not read ~/.config/ldb",
                    "Default/Local Extension Settings/000009.ldb",
                ],
                ["Could not read " + bad_idb, "ValueError"],
            ],
        )
        check(
            "hostile: a corrupt Local State still shows its profile directories",
            sorted(dirs["~/.config/corrupt"]),
            ["Default"],
        )
        rows = table.split("\n\n")[0].splitlines()
        check(
            "table: control characters in a name cannot break a line",
            ("\x1b" in table, len({len(line) for line in rows}), "line break" in table),
            (False, 1, True),
        )
        check(
            "markdown: a name cannot add a row, a column or a code span",
            [
                (line.count("|") - line.count("\\|"), "\\`x\\`" in line)
                for line in markdown.split("\n\n")[0].splitlines()
                if "break" in line
            ],
            [(14, True)],
        )
        check(
            "notes: text from a file cannot add a line or reach the terminal raw",
            (
                [t for t in (table, markdown) if "\x1b" in t],
                [n for n in table.splitlines() if n.startswith("FAKE")],
                "Evil [31m FAKE LINE" in table,
            ),
            ([], [], True),
        )
        check(
            "errors: a --scan directory that is not there is said so",
            "--scan" in scan_out and "not a directory" in scan_out,
            True,
        )
        check(
            "json: no NaN or Infinity, which a strict parser refuses",
            [word for word in ("NaN", "Infinity") if word in as_json],
            [],
        )

    running = {}
    with fake_home(running=running) as home:
        config = os.path.join(home, ".config")
        # A running browser must show up somewhere even if nothing of its
        # directory could be read.
        write(os.path.join(config, "nothing", "Local State"), '{"profile": ')
        write(
            os.path.join(config, "allbad", "Local State"),
            {"profile": {"info_cache": {"Default": None}}},
        )
        for name, pid in (("nothing", 77), ("allbad", 78)):
            running[os.path.join(config, name)] = {
                "pid": pid,
                "exe": "/opt/google/chrome/chrome",
                "display": None,
                "cdp_port": None,
            }
        table = run()
        check(
            "running: a browser on an unreadable directory is still reported",
            ("pid 77" in table, "pid 78" in table),
            (True, True),
        )

    with fake_home() as home:
        proc = os.path.join(home, "proc")
        chrome = "/opt/google/chrome/chrome"
        # After the pid counter wraps, a `chrome URL` helper can have the lower pid.
        process(proc, "90", chrome, chrome + " https://example.invalid/", start=999)
        process(proc, "4000000", chrome, chrome, start=5)
        # One whose stat cannot be read (it is exiting) must not be taken for the oldest.
        process(proc, "50", chrome, chrome + " https://example.invalid/x")
        process(proc, "700", chrome, chrome + "\0--user-data-dir=rel/dir\0")
        write(os.path.join(home, "pw", "DevToolsActivePort"), b"\xff\xfe\n")
        process(
            proc,
            "800",
            chrome,
            f"{chrome}\0--remote-debugging-port=0\0--user-data-dir={home}/pw\0",
        )
        # The browser's own environment reads empty, so the default directory
        # has to come from this tool's $XDG_CONFIG_HOME, as discovery's does.
        os.environ["XDG_CONFIG_HOME"] = os.path.join(home, "xdg")
        try:
            got = {
                u.replace(home, "~"): (b["pid"], b["cdp_port"])
                for u, b in cp.running_browsers(proc).items()
            }
        except ValueError as e:
            got = f"{type(e).__name__}: {e}"
        check(
            "running: oldest browser is the root whatever its pid; relative dir with no cwd unknown; "
            "odd DevToolsActivePort ignored; default dir under $XDG_CONFIG_HOME",
            got,
            {
                "~/xdg/google-chrome": (4000000, None),
                "?relative:rel/dir:700": (700, None),
                "~/pw": (800, "0"),
            },
        )

    tmp = tempfile.mkdtemp(dir=TMP)
    write(
        os.path.join(tmp, "000004.ldb"),
        table_file({b"a": (5, b"v")}, compress=False, repeat=3),
    )
    problems = []
    got = cp.leveldb_dict(tmp, problems)
    check(
        "leveldb: a table listing one block again and again is read once, then refused",
        (got, [p.split(": ")[0] for p in problems], "listed twice" in problems[0]),
        ({b"a": b"v"}, [os.path.basename(tmp) + "/000004.ldb"], True),
    )
    # Blocks at different offsets that share their bytes: each would be read.
    write(
        os.path.join(tmp, "000004.ldb"),
        table_file({b"a": (5, b"v")}, compress=False, extra=[(1, 3), (2, 2)]),
    )
    problems = []
    check(
        "leveldb: a table whose blocks overlap is read up to the first that does",
        (cp.leveldb_dict(tmp, problems), ["overlaps" in p for p in problems]),
        ({b"a": b"v"}, [True]),
    )
    bombs = {
        "more than it declares": varint(3) + b"\x08abc" + b"\x09\x03" * 50,
        "more than any real block": varint(1 << 40) + b"\x08abc",
    }
    got = {}
    for name, bomb in bombs.items():
        try:
            got[name] = len(cp.snappy_decompress(bomb))
        except ValueError:
            got[name] = "ValueError"
    check(
        "snappy: a block that unpacks past its declared or any sane length is refused",
        got,
        dict.fromkeys(bombs, "ValueError"),
    )
    # A file that is listed and cannot be opened (root opens anything).
    locked = os.path.join(tmp, "000010.ldb")
    write(locked, b"x")
    os.chmod(locked, 0)
    problems = []
    try:
        cp.leveldb_dict(tmp, problems, "db")
    finally:
        os.remove(locked)
    check(
        "leveldb: a file that cannot be opened is a problem naming it, without its path",
        [p for p in problems if "000010" in p] if os.geteuid() else "skipped as root",
        ["db/000010.ldb: PermissionError: Permission denied"]
        if os.geteuid()
        else "skipped as root",
    )
    many = tempfile.mkdtemp(dir=TMP)
    write(
        os.path.join(many, "000003.log"),
        log_file({b"k%d" % i: b"v" for i in range(50)}),
    )
    write(os.path.join(many, "000005.log"), log_file({b"late": b"v"}, sequence=99))
    limit, cp.MAX_LEVELDB_ENTRIES = cp.MAX_LEVELDB_ENTRIES, 10
    problems = []
    try:
        got = cp.leveldb_dict(many, problems, "db")
    finally:
        cp.MAX_LEVELDB_ENTRIES = limit
    check(
        "leveldb: a file with more entries than the limit is cut there and reported",
        (sorted(got)[:2], len(got), [p.split(": ")[0] for p in problems]),
        ([b"k0", b"k1"], 11, ["db/000003.log"]),
    )
    problems = []
    check(
        "leveldb: no file is started once the report's time is used up",
        (cp.leveldb_dict(many, problems, "db", time.monotonic() - 1), len(problems)),
        ({}, 1),
    )
    try:
        got = cp.snappy_decompress(varint(9) + b"\x08abc")
    except ValueError:
        got = "ValueError"
    check("snappy: a block shorter than it declares is refused", got, "ValueError")
    problems = []
    check(
        "leveldb: a directory that cannot be listed is a problem, not an exception",
        (cp.leveldb_dict(os.path.join(tmp, "nope"), problems, "store"), problems),
        ({}, ["store: FileNotFoundError: No such file or directory"]),
    )

    # A V8 string is preceded by its length. For some lengths that byte is
    # itself a character an address may start with: 45 is "-".
    address = "a" * 29 + "@example.invalid"
    profile = os.path.join(tempfile.mkdtemp(dir=TMP), "Default")
    write(
        os.path.join(
            profile, "IndexedDB", "https_claude.ai_0.indexeddb.leveldb", "000003.log"
        ),
        log_file(
            {
                b"k": b'"\x24'
                + UUID_B.encode()
                + b'"\x0demail_address"'
                + bytes([len(address)])
                + address.encode()
                + b'"'
            }
        ),
    )
    with fake_home():
        check(
            "email: the length byte before an address is not taken for its first character",
            cp.emails_for({UUID_B}, [profile], []),
            {UUID_B: (address, "claude.ai site data")},
        )
    check(
        "width: joiners and variation selectors take no column",
        (
            cp.width("a" + chr(0x200D) + "b" + chr(0xFE0F)),
            cp.width("日本"),
            cp.width("e" + chr(0x301)),
        ),
        (2, 4, 1),
    )


def test_parse_cmdline():
    check(
        "cmdline: NUL separated browser",
        cp.parse_cmdline(
            "/opt/x/chrome\0--user-data-dir=/a/b\0--remote-debugging-port=0\0about:blank\0"
        ),
        (True, {"--user-data-dir": "/a/b", "--remote-debugging-port": "0"}),
    )
    check(
        "cmdline: space separated, path with spaces, trailing URL",
        cp.parse_cmdline(
            "/opt/x/chrome --user-data-dir=/a/my dir --no-first-run --remote-debugging-port=9222 about:blank"
        ),
        (True, {"--user-data-dir": "/a/my dir", "--remote-debugging-port": "9222"}),
    )
    check(
        "cmdline: child process",
        cp.parse_cmdline("/opt/x/chrome --type=renderer --user-data-dir=/a/b")[0],
        False,
    )
    check("cmdline: no options", cp.parse_cmdline("/opt/x/chrome\0"), (True, {}))
    spaced_dir = os.path.join(tempfile.mkdtemp(dir=TMP), "my dir")
    os.makedirs(spaced_dir)
    check(
        "cmdline: space separated, URL straight after --user-data-dir",
        cp.parse_cmdline(
            f"/opt/x/chrome --user-data-dir={spaced_dir} https://example.invalid/a b --no-first-run"
        )[1],
        {"--user-data-dir": spaced_dir},
    )
    check(
        "cmdline: NUL separated, URL straight after --user-data-dir",
        cp.parse_cmdline(
            "/opt/x/chrome\0--user-data-dir=/a/b\0https://example.invalid/\0"
        )[1],
        {"--user-data-dir": "/a/b"},
    )
    check(
        "cmdline: relative --user-data-dir is taken from the browser's cwd",
        cp.parse_cmdline("/opt/x/chrome\0--user-data-dir=rel/p\0", cwd="/base")[1],
        {"--user-data-dir": "/base/rel/p"},
    )
    snap_exe = "/snap/chromium/1/usr/lib/chromium-browser/chrome"
    check(
        "default dir: snap's private $HOME is not used",
        [
            cp.default_user_data_dir(snap_exe, {"HOME": "/h/snap/chromium/1", **env})
            for env in (
                {"SNAP_USER_COMMON": "/h/snap/chromium/common"},
                {"SNAP_REAL_HOME": "/h"},
            )
        ],
        ["/h/snap/chromium/common/chromium"] * 2,
    )


def snappy_literal(data):
    """`data` as Snappy that is one long literal (valid, just not compressed)."""
    return (
        varint(len(data)) + bytes([61 << 2]) + struct.pack("<H", len(data) - 1) + data
    )


def table_file(entries, compress, repeat=1, extra=()):
    """A LevelDB .ldb: one data block, {key: (sequence, value or None for a deletion)}.

    `repeat` lists that block so many times in the index, and `extra` adds
    (offset, size) entries after it, as no real table does.
    """

    def block(pairs):
        raw = b"".join(
            varint(0) + varint(len(k)) + varint(len(v)) + k + v for k, v in pairs
        ) + struct.pack("<II", 0, 1)  # one restart point, at offset 0
        return (
            snappy_literal(raw) + b"\x01" if compress else raw + b"\x00"
        ) + b"\0" * 4

    data = block(
        (key + struct.pack("<Q", seq << 8 | (value is not None)), value or b"")
        for key, (seq, value) in sorted(entries.items())
    )
    index = block(
        [(b"\xff", varint(0) + varint(len(data) - 5))] * repeat
        + [(b"\xff", varint(offset) + varint(size)) for offset, size in extra]
    )
    handles = varint(0) + varint(0) + varint(len(data)) + varint(len(index) - 5)
    return data + index + handles.ljust(40, b"\0") + bytes.fromhex("57fb808b247547db")


def test_leveldb():
    # 9 bytes: literal "abc", then a 6-byte copy from 3 back (overlapping).
    check(
        "snappy: literal + overlapping copy",
        cp.snappy_decompress(b"\x09\x08abc\x09\x03"),
        b"abcabcabc",
    )
    tmp = tempfile.mkdtemp(dir=TMP)
    write(
        os.path.join(tmp, "000003.log"),
        log_file({b"a": b"old", b"gone": b"x"}, sequence=1),
    )
    write(
        os.path.join(tmp, "000005.log"),
        log_file({b"a": b"new", b"gone": None}, sequence=10),
    )
    write(os.path.join(tmp, "LOCK"), b"")
    check(
        "leveldb: newest value wins, deletions drop the key",
        (cp.leveldb_dict(tmp, problems := []), problems),
        ({b"a": b"new"}, []),
    )
    for compress in (False, True):
        tmp = tempfile.mkdtemp(dir=TMP)
        big = bytes(range(256)) * 20
        write(
            os.path.join(tmp, "000004.ldb"),
            table_file(
                {b"a": (5, b"table"), b"big": (6, big), b"gone": (7, None)}, compress
            ),
        )
        write(
            os.path.join(tmp, "000003.log"),
            log_file({b"a": b"older", b"gone": b"x"}, sequence=1),
        )
        write(os.path.join(tmp, "000009.ldb"), b"not a table at all" * 10)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            got = cp.leveldb_dict(tmp, problems := [], "db")
        check(
            f"leveldb: table ({'snappy' if compress else 'uncompressed'}) beats older log, "
            "a bad file is a problem and nothing is printed",
            (got, [p.split(": ")[0] for p in problems], err.getvalue()),
            ({b"a": b"table", b"big": big}, ["db/000009.ldb"], ""),
        )


def build_home(home):
    config = os.path.join(home, ".config")
    main = os.path.join(config, "google-chrome")
    user_data_dir(
        main,
        {
            "Default": (
                {"name": "Main", "user_name": "main@example.invalid"},
                {
                    "google": {"services": {"consented_to_sync": True}},
                    "sync": {"has_setup_completed": True},
                    "account_info": [{"email": "web@example.invalid"}],
                    **extension(disable_reasons=[]),
                },
            ),
            "Profile 1": (
                {"name": "No sync", "user_name": "second@example.invalid"},
                extension(disable_reasons=[1]),
            ),
            "Profile 2": ({"name": "Legacy", "user_name": ""}, extension(state=0)),
            "Profile 9": ({"name": "Gone"}, None),
        },
        last_active=["Default"],
    )
    storage(
        os.path.join(main, "Default"),
        accountUuid=UUID_A,
        tokenOrg={"uuid": "org-1"},
        tokenScope=SECRET,
        codeVerifier=SECRET,
        oauthState=SECRET,
        accessToken=SECRET,
        bridgeDisplayName="laptop",
    )
    storage(
        os.path.join(main, "Profile 1"),
        accountUuid=UUID_B,
        tokenScope=SECRET,
        lastAuthFailureReason="session_expired",
    )
    write(
        os.path.join(home, ".claude.json"),
        {"oauthAccount": {"accountUuid": UUID_A, "emailAddress": "a@example.invalid"}},
    )
    write(
        os.path.join(
            main,
            "Default",
            "IndexedDB",
            "https_claude.ai_0.indexeddb.leveldb",
            "000003.log",
        ),
        log_file(
            {
                # The account's own email sits next to its UUID at the very
                # start of the value; another record's email follows later.
                b"k": b'o"\x04uuid"\x24'
                + UUID_B.encode()
                + b'"\x0demail_address"\x11b@example.invalid'
                + b'"'
                + b" " * 300
                + b'"\x05email"\x15wrong@example.invalid{'
            }
        ),
    )
    # Files this tool cannot make sense of: one directory is reported as an
    # error, the other read as far as it goes.
    write(
        os.path.join(config, "broken", "Local State"),
        {"profile": {"info_cache": {"Default": None}}},
    )
    odd = os.path.join(config, "odd")
    user_data_dir(odd, {"Default": ({"name": 5}, extension(disable_reasons=[]))})
    storage(
        os.path.join(odd, "Default"), accountUuid=5, tokenOrg="x", tokenScope=SECRET
    )
    user_data_dir(
        os.path.join(home, "elsewhere-real"), {"Default": ({"name": "moved"}, {})}
    )
    os.symlink(os.path.join(home, "elsewhere-real"), os.path.join(config, "linked"))
    write(os.path.join(config, "Electron App", "Local State"), {"os_crypt": {}})
    write(os.path.join(config, "Electron App", "Preferences"), {})
    write(os.path.join(config, "headless", "Local State"), {"os_crypt": {}})
    write(os.path.join(config, "headless", "Default", "Preferences"), {})
    for where in (
        "chrome/work",
        ".local/share/usage/accounts/x/chrome",
        ".local/state/ext/profile",
        ".cache/pw/mcp-chrome-1",
        "src/repo/tmp/chrome-profile",
        ".local/share/a/b/c/d/too-deep",
    ):
        user_data_dir(os.path.join(home, where), {"Default": ({"name": where}, {})})


def build_proc(proc, home):
    def process(pid, exe, cmdline):
        os.makedirs(os.path.join(proc, pid))
        os.symlink(exe, os.path.join(proc, pid, "exe"))
        os.symlink(home, os.path.join(proc, pid, "cwd"))
        write(os.path.join(proc, pid, "cmdline"), cmdline)
        write(os.path.join(proc, pid, "environ"), f"HOME={home}\0DISPLAY=:7\0")

    work = os.path.join(home, "chrome", "work")
    write(os.path.join(work, "DevToolsActivePort"), "41000\n/devtools/browser/x\n")
    process("100", "/opt/google/chrome/chrome", "/opt/google/chrome/chrome")
    # A later `chrome URL` hands its URL over and exits; it is not the root.
    process(
        "150",
        "/opt/google/chrome/chrome",
        "/opt/google/chrome/chrome https://example.invalid/",
    )
    process(
        "600",
        "/opt/google/chrome/chrome",
        "/opt/google/chrome/chrome\0--user-data-dir=chrome/relative\0https://example.invalid/\0",
    )
    process(
        "101",
        "/opt/google/chrome/chrome",
        "/opt/google/chrome/chrome --type=renderer --user-data-dir=/nowhere",
    )
    process(
        "200",
        "/opt/google/chrome/chrome (deleted)",
        f"/opt/google/chrome/chrome --remote-debugging-port=0 --user-data-dir={work} about:blank",
    )
    process(
        "300",
        "/usr/lib/chromium/chromium",
        "/usr/lib/chromium/chromium\0--user-data-dir=/elsewhere/x\0",
    )
    process("400", "/usr/bin/python3", "python3 --user-data-dir=/not/a/browser")
    process("500", "/somewhere/chrome", "/somewhere/chrome")


def test_report():
    home = tempfile.mkdtemp(dir=TMP)
    proc = os.path.join(home, "proc")
    saved = {k: os.environ.get(k) for k in ("HOME", "XDG_CONFIG_HOME")}
    os.environ["HOME"] = home
    os.environ.pop("XDG_CONFIG_HOME", None)
    try:
        build_home(home)
        build_proc(proc, home)
        running = cp.running_browsers(proc)
        check(
            "running: browsers by user-data-dir, children and non-browsers skipped",
            {
                u.replace(home, "~"): (b["pid"], b["cdp_port"], b["display"])
                for u, b in running.items()
            },
            {
                "~/.config/google-chrome": (100, None, "DISPLAY=:7"),
                "~/chrome/work": (200, "41000", "DISPLAY=:7"),
                "/elsewhere/x": (300, None, "DISPLAY=:7"),
                "?unknown-default-for:/somewhere/chrome:500": (500, None, "DISPLAY=:7"),
                "~/chrome/relative": (600, None, "DISPLAY=:7"),
            },
        )

        def found(**kw):
            return [u.replace(home, "~") for u in cp.user_data_dirs({}, **kw)]

        default = [
            "~/.config/Electron App",
            "~/.config/broken",
            "~/.config/google-chrome",
            "~/.config/headless",
            "~/.config/odd",
            "~/.local/share/usage/accounts/x/chrome",
            "~/.local/state/ext/profile",
            "~/chrome/work",
            "~/elsewhere-real",  # reached through the ~/.config/linked symlink
        ]
        check("discovery: default roots, depth limited", found(), default)
        check(
            "discovery: --cache",
            found(cache=True),
            sorted(default + ["~/.cache/pw/mcp-chrome-1"]),
        )
        check(
            "discovery: --scan",
            found(scan=[os.path.join(home, "src")]),
            sorted(default + ["~/src/repo/tmp/chrome-profile"]),
        )
        check(
            "discovery: --scan of a user-data-dir itself",
            found(scan=[os.path.join(home, "src", "repo", "tmp", "chrome-profile")]),
            sorted(default + ["~/src/repo/tmp/chrome-profile"]),
        )

        real_running, cp.running_browsers = cp.running_browsers, lambda: running
        try:
            report = cp.collect()
            out = io.StringIO(run("--web-logins"))
            markdown, as_json = run("--format", "markdown"), run("--json")
        finally:
            cp.running_browsers = real_running
        check("json: main() prints the same report", json.loads(as_json), report)
        check(
            "markdown: a header, a rule and one line per existing profile",
            [line.count("|") for line in markdown.split("\n\n")[0].splitlines()],
            [13]
            * (
                2
                + sum(
                    p["exists"] for d in report["user_data_dirs"] for p in d["profiles"]
                )
            ),
        )
        check(
            "errors: an unreadable profile is reported, not fatal",
            (
                [
                    (str(e["user_data_dir"]).replace(home, "~"), e["error"])
                    for e in report["errors"]
                ],
                "Could not read" in out.getvalue(),
            ),
            (
                [
                    (
                        "~/.config/broken",
                        "Default: its info_cache entry is not an object",
                    )
                ],
                True,
            ),
        )
        odd = {
            d["user_data_dir"].replace(home, "~"): d for d in report["user_data_dirs"]
        }["~/.config/odd"]["profiles"][0]
        check(
            "errors: wrong-typed name, account and org are dropped",
            (
                odd["name"],
                odd["claude_extension"]["account_uuid"],
                odd["claude_extension"]["org_uuid"],
            ),
            (None, None, None),
        )
        dirs = {
            d["user_data_dir"].replace(home, "~"): d for d in report["user_data_dirs"]
        }
        check(
            "report: Electron app left out, headless dir kept, running-only dir has no profile list",
            (sorted(dirs), sorted(report["unmatched_running"])),
            (
                sorted(set(default) - {"~/.config/Electron App"}),
                [
                    "/elsewhere/x",
                    os.path.join(home, "chrome", "relative"),
                    "?unknown-default-for:/somewhere/chrome:500",
                ],
            ),
        )
        main = {p["dir"]: p for p in dirs["~/.config/google-chrome"]["profiles"]}
        check(
            "report: sign-in, sync, windows, web logins",
            [
                (
                    p["exists"],
                    p["chrome_signin"],
                    p["sync"],
                    p["windows_open"],
                    p["web_accounts"],
                )
                for p in main.values()
            ],
            [
                (True, "main@example.invalid", True, True, ["web@example.invalid"]),
                (True, "second@example.invalid", False, False, []),
                (True, None, None, False, []),
                (False, None, None, False, []),
            ],
        )
        check(
            "report: a dir with no browser has no open windows",
            (
                dirs["~/.local/state/ext/profile"]["running"],
                dirs["~/chrome/work"]["running"]["pid"],
            ),
            (None, 200),
        )
        ext = {d: p["claude_extension"] for d, p in main.items()}
        check(
            "extension: enabled, disabled (reasons), disabled (legacy state), missing",
            [(e["installed"], e.get("enabled")) for e in ext.values()],
            [(True, True), (True, False), (True, False), (False, None)],
        )
        check(
            "extension: account, sign-in state, email from ~/.claude.json and from site data",
            [
                (
                    e["version"],
                    e["signed_in"],
                    e["auth_failure"],
                    e["account_email"],
                    e["email_source"],
                    e["browser_name"],
                )
                for e in (ext["Default"], ext["Profile 1"])
            ],
            [
                ("1.2.3", True, None, "a@example.invalid", "~/.claude.json", "laptop"),
                (
                    "1.2.3",
                    False,
                    "session_expired",
                    "b@example.invalid",
                    "claude.ai site data",
                    None,
                ),
            ],
        )
        check(
            "extension: installed but never opened has no account",
            ext["Profile 2"].get("account_uuid"),
            None,
        )
        check(
            "table: an email matched from site data is marked as a guess, one from ~/.claude.json is not",
            [
                text in out.getvalue()
                for text in (
                    " ~b@example.invalid",
                    " a@example.invalid",
                    "~a@example.invalid",
                )
            ],
            [True, True, False],
        )
        lines = out.getvalue().split("\n\n")[0].splitlines()
        check(
            "table: every line the same width",
            len({cp.width(line) for line in lines}),
            1,
        )
        check(
            "table: stale profile left out and counted",
            ("Gone" in out.getvalue(), "1 profile(s) listed" in out.getvalue()),
            (False, True),
        )
        check(
            "secrets: nothing from the extension's token storage in any output",
            [SECRET in text for text in (out.getvalue(), markdown, as_json)],
            [False] * 3,
        )
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


CIPHERTEXT = b"CIPHERTEXT-SENTINEL"  # stands in for every encrypted value
PLAINTEXT = b"hunter2-SENTINEL"  # an untagged value: its start is no tag


def secrets_db(path, table, column, values, wal=False):
    """A SQLite database as Chrome lays it out, cut down to the columns that matter.

    Returns the connection when `wal`, to be kept open so that the -wal and
    -shm files stay. The rows are committed in rollback-journal mode first,
    because only the main file is read back; one more row then goes to the
    -wal file, and reaches the main file when the connection is closed.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    con.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, {column} BLOB)")
    con.executemany(
        f"INSERT INTO {table} ({column}) VALUES (?)", [(v,) for v in values]
    )
    con.commit()
    if not wal:
        con.close()
        return None
    con.execute("PRAGMA journal_mode=WAL")
    con.execute(f"INSERT INTO {table} ({column}) VALUES (?)", (values[0],))
    con.commit()
    return con


def cookies(path, *tags, **kw):
    return secrets_db(
        path, "cookies", "encrypted_value", [t + CIPHERTEXT for t in tags], **kw
    )


def logins(path, *tags):
    secrets_db(path, "logins", "password_value", [t + CIPHERTEXT for t in tags])


def snapshot(root):
    """{path: (size, mtime, inode)} of everything below `root`."""
    out = {}
    for parent, dirs, files in os.walk(root):
        for name in dirs + files:
            st = os.lstat(os.path.join(parent, name))
            out[os.path.join(parent, name)] = (st.st_size, st.st_mtime_ns, st.st_ino)
    return out


def test_password_store():
    check(
        "password store: flag from a NUL separated and a space separated command line",
        [
            cp.password_store_flag(cp.parse_cmdline(raw)[1])
            for raw in (
                "/opt/x/chrome\0--password-store=gnome-libsecret\0about:blank\0",
                "/opt/x/chrome --password-store=basic https://example.invalid/ --x=y",
                "/opt/x/chrome\0--user-data-dir=/a/b\0",
            )
        ],
        ["gnome-libsecret", "basic", None],
    )
    home = tempfile.mkdtemp(dir=TMP)
    config, proc = os.path.join(home, ".config"), os.path.join(home, "proc")
    saved = {k: os.environ.get(k) for k in ("HOME", "XDG_CONFIG_HOME")}
    os.environ["HOME"] = home
    os.environ.pop("XDG_CONFIG_HOME", None)
    writers = []
    try:

        def udd(name, *profiles, flag=None, pid=None):
            path = os.path.join(config, name)
            user_data_dir(path, {p: ({"name": p}, {}) for p in profiles or ["Default"]})
            if pid:
                os.makedirs(os.path.join(proc, pid))
                os.symlink("/opt/google/chrome/chrome", os.path.join(proc, pid, "exe"))
                write(
                    os.path.join(proc, pid, "cmdline"),
                    f"/opt/google/chrome/chrome --user-data-dir={path}"
                    + (f" --password-store={flag}" if flag else "")
                    + " https://example.invalid/",
                )
                write(os.path.join(proc, pid, "environ"), f"HOME={home}\0")
            return path

        path = udd("basic", flag="basic", pid="10")
        cookies(os.path.join(path, "Default", "Cookies"), b"v10", b"v10")
        path = udd("keyring", "Default", "Profile 1")
        cookies(os.path.join(path, "Default", "Network", "Cookies"), b"v11")
        logins(os.path.join(path, "Profile 1", "Login Data"), b"v11", b"v11")
        secrets_db(
            os.path.join(path, "Profile 1", "Web Data"),
            "token_service",
            "encrypted_token",
            [b"v11" + CIPHERTEXT],
        )
        path = udd("mixed")
        cookies(os.path.join(path, "Default", "Cookies"), b"v10")
        logins(os.path.join(path, "Default", "Login Data For Account"), b"v11", b"v11")
        path = udd("wrong-flag", flag="basic", pid="20")
        cookies(os.path.join(path, "Default", "Extension Cookies"), b"v11")
        path = udd("flag-only", flag="gnome-libsecret", pid="30")
        path = udd("running-no-flag", pid="40")
        cookies(os.path.join(path, "Default", "Safe Browsing Cookies"), b"v12")
        # No tagged value anywhere: no databases at all, then an empty file,
        # a table of empty values and an untagged value.
        udd("no-files")
        path = udd("no-data")
        write(os.path.join(path, "Default", "Cookies"), b"")
        secrets_db(
            os.path.join(path, "Default", "Extension Cookies"),
            "cookies",
            "encrypted_value",
            [b"", None],
        )
        secrets_db(
            os.path.join(path, "Default", "Login Data"),
            "logins",
            "password_value",
            [PLAINTEXT],
        )
        # Not a database, and a database without the table.
        path = udd("corrupt")
        write(os.path.join(path, "Default", "Cookies"), b"not a database " * 300)
        secrets_db(os.path.join(path, "Default", "Login Data"), "other", "x", [b"v10"])
        path = udd("corrupt-in-part", "Default", "Profile 1")
        write(os.path.join(path, "Default", "Cookies"), b"not a database " * 300)
        cookies(os.path.join(path, "Profile 1", "Cookies"), b"v10")
        # A WAL database: once with its side files and a writer holding it
        # open, once left without them (opening that one read-only, but not
        # immutable, would make SQLite create them).
        path = udd("wal", "Default", "Profile 1")
        writers.append(
            cookies(os.path.join(path, "Default", "Cookies"), b"v11", wal=True)
        )
        cookies(os.path.join(path, "Profile 1", "Cookies"), b"v11", wal=True).close()
        check(
            "password store: fixture has one WAL database with side files, one without",
            sorted(
                os.path.relpath(p, path)
                for p in snapshot(path)
                if "Cookies" in os.path.basename(p)
            ),
            [
                "Default/Cookies",
                "Default/Cookies-shm",
                "Default/Cookies-wal",
                "Profile 1/Cookies",
            ],
        )

        def run(*argv):
            text = io.StringIO()
            with contextlib.redirect_stdout(text):
                sys.argv = ["chrome-profiles.py", *argv]
                cp.main()
            return text.getvalue()

        running = cp.running_browsers(proc)
        before = snapshot(config)
        real_running, cp.running_browsers = cp.running_browsers, lambda: running
        try:
            report = cp.collect()
            table, markdown, as_json = run(), run("--format", "markdown"), run("--json")
        finally:
            cp.running_browsers = real_running
        after = snapshot(config)
        stores = {
            os.path.basename(d["user_data_dir"]): d.get("password_store") or {}
            for d in report["user_data_dirs"]
        }
        check(
            "password store: nothing in any profile created, changed or removed",
            (len(stores), stores["wal"].get("on_disk"), after == before),
            (11, "keyring", True),
        )
        check(
            "password store: the running browser's flag",
            {os.path.basename(u): b.get("password_store") for u, b in running.items()},
            {
                "basic": "basic",
                "wrong-flag": "basic",
                "flag-only": "gnome-libsecret",
                "running-no-flag": None,
            },
        )
        check(
            "password store: flag, store on disk and value counts",
            {
                name: (
                    s.get("flag"),
                    s.get("on_disk"),
                    [n for n in s.get("values", {}).values()],
                )
                for name, s in stores.items()
            },
            {  # counts: basic, keyring, portal, other
                "basic": ("basic", "basic", [2, 0, 0, 0]),
                "keyring": (None, "keyring", [0, 4, 0, 0]),
                "mixed": (None, "mixed", [1, 2, 0, 0]),
                "wrong-flag": ("basic", "keyring", [0, 1, 0, 0]),
                "flag-only": ("gnome-libsecret", None, [0, 0, 0, 0]),
                "running-no-flag": (None, "portal", [0, 0, 1, 0]),
                "no-files": (None, None, [0, 0, 0, 0]),
                "no-data": (None, None, [0, 0, 0, 1]),
                "corrupt": (None, None, [0, 0, 0, 0]),
                "corrupt-in-part": (None, "basic", [1, 0, 0, 0]),
                # 1 of the open database's 2 (the other is in its -wal) + 2
                "wal": (None, "keyring", [0, 3, 0, 0]),
            },
        )
        check(
            "password store: value counts are named in the JSON",
            list(stores["basic"].get("values", {})),
            ["basic", "keyring", "portal", "other"],
        )
        check(
            "password store: only mixed data and a contradicted flag disagree",
            sorted(name for name, s in stores.items() if s.get("disagreement")),
            ["mixed", "wrong-flag"],
        )
        check(
            "password store: a corrupt database is named, and costs neither the directory nor the report",
            (
                {
                    name: [u["file"] for u in s.get("unreadable", [])]
                    for name, s in stores.items()
                    if s.get("unreadable")
                },
                sorted(
                    (os.path.basename(e["user_data_dir"]), e["error"].split(": ")[0])
                    for e in report["errors"]
                ),
                [
                    n
                    for n in table.splitlines()
                    if "Could not read" in n and "corrupt" in n
                ]
                != [],
            ),
            (
                {
                    "corrupt": ["Default/Cookies", "Default/Login Data"],
                    "corrupt-in-part": ["Default/Cookies"],
                },
                [
                    ("corrupt", "Default/Cookies"),
                    ("corrupt", "Default/Login Data"),
                    ("corrupt-in-part", "Default/Cookies"),
                ],
                True,
            ),
        )
        header, groups, _ = cp.rows_for(report, False)
        column = header.index("pw store") if "pw store" in header else 0
        check(
            "password store: table cells",
            {os.path.basename(g[0][0]): g[0][column] for g in groups},
            {
                "basic": "basic",
                "keyring": "keyring",
                "mixed": "MIXED basic 1 keyring 2",
                "wrong-flag": "keyring BUT flag basic",
                "flag-only": "? (flag gnome-libsecret)",
                "running-no-flag": "portal",
                "no-files": "?",
                "no-data": "?",
                "corrupt": "? (unreadable)",
                "corrupt-in-part": "basic",
                "wal": "keyring",
            },
        )
        lines = table.split("\n\n")[0].splitlines()
        check(
            "password store: boxed table names a directory's store once, and stays aligned",
            (
                [line.count("keyring") for line in lines if "Profile 1" in line][:1],
                len({cp.width(line) for line in lines}),
            ),
            ([0], 1),
        )
        check(
            "password store: only the database with a -wal file is listed as unread",
            {name: s["wal_unread"] for name, s in stores.items() if s["wal_unread"]},
            {"wal": ["Default/Cookies"]},
        )
        check(
            "password store: an unread -wal file is noted under the table and the Markdown",
            [
                [
                    line.split(": ", 1)[1].split(" database(s)")[0]
                    for line in text.split("\n\n", 1)[-1].splitlines()
                    if line.startswith("Password store of ") and "-wal" in line
                ]
                for text in (table, markdown)
            ],
            [["1"], ["1"]],
        )
        check(
            "password store: disagreements are noted under the table and the Markdown",
            [
                sorted(
                    line.split(":")[0].replace(config + os.sep, "")
                    for line in text.split("\n\n", 1)[-1].splitlines()
                    if line.startswith("Password store of ") and "-wal" not in line
                )
                for text in (table, markdown)
            ],
            [["Password store of mixed", "Password store of wrong-flag"]] * 2,
        )
        check(
            "password store: JSON carries it; no value, or start of one, in any output",
            [
                (
                    "pw store" in text or '"password_store": {' in text,
                    any(s.decode() in text for s in (CIPHERTEXT, PLAINTEXT[:3])),
                )
                for text in (table, markdown, as_json)
            ],
            [(True, False)] * 3,
        )
    finally:
        for con in writers:
            con.close()
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_password_store_hostile():
    """Databases in shapes Chrome would not write cost one file, not a directory."""
    with fake_home(running={}) as home:
        config = os.path.join(home, ".config")
        # Chrome renamed the column: the rows must not be counted as untagged.
        secrets_db(
            os.path.join(config, "nocolumn", "Default", "Cookies"),
            "cookies",
            "renamed_value",
            [b"v10" + CIPHERTEXT],
        )
        # A view that never ends where the table should be.
        slow = os.path.join(config, "slow", "Default", "Cookies")
        os.makedirs(os.path.dirname(slow))
        con = sqlite3.connect(slow)
        con.execute(
            "CREATE VIEW cookies AS WITH RECURSIVE n(i) AS"
            " (SELECT 1 UNION ALL SELECT i + 1 FROM n)"
            " SELECT x'763130' AS encrypted_value FROM n"
        )
        con.commit()
        con.close()
        # A directory whose name is not UTF-8.
        latin = os.path.join(os.fsencode(config), b"caf\xe9").decode(
            "utf-8", "surrogateescape"
        )
        cookies(os.path.join(latin, "Default", "Cookies"), b"v11")
        # A table a running browser has created but not yet checkpointed: the
        # main file does not have it, and the reason is worth saying.
        fresh = os.path.join(config, "fresh", "Default", "Cookies")
        os.makedirs(os.path.dirname(fresh))
        writer = sqlite3.connect(fresh)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE cookies (encrypted_value BLOB)")
        writer.execute("INSERT INTO cookies VALUES (?)", (b"v11" + CIPHERTEXT,))
        writer.commit()
        # And one whose main file is still empty, every page being in the -wal.
        empty = os.path.join(config, "fresh", "Default", "Login Data")
        write(empty, b"")
        write(empty + "-wal", b"\0" * 32)  # stands in for a first transaction
        # An endless view again, each row of which takes seconds to build:
        # the clock is only looked at between rows' steps.
        heavy = os.path.join(config, "heavy", "Default", "Cookies")
        os.makedirs(os.path.dirname(heavy))
        con = sqlite3.connect(heavy)
        con.execute(
            "CREATE VIEW cookies AS WITH RECURSIVE n(i) AS"
            " (SELECT 1 UNION ALL SELECT i + 1 FROM n)"
            " SELECT CAST(replace(hex(zeroblob(20000000)), '0', 'ab') AS BLOB)"
            " AS encrypted_value FROM n"
        )
        con.commit()
        con.close()
        # Profile names that are links to one directory: its databases are
        # one set, to be read and counted once.
        links = os.path.join(config, "links")
        user_data_dir(
            links,
            {
                d: ({}, None)
                for d in ("Default", *(f"Profile {i}" for i in range(1, 6)))
            },
        )
        write(os.path.join(links, "Default", "Preferences"), {})
        cookies(os.path.join(links, "Default", "Cookies"), b"v10")
        for i in range(1, 6):
            os.symlink("Default", os.path.join(links, f"Profile {i}"))
        # Beside a database that is all there: an empty -wal (SQLite leaves
        # one after a truncating checkpoint) and a directory of that name.
        # Neither holds anything unread.
        tokens = os.path.join(config, "fresh", "Default", "Web Data")
        secrets_db(tokens, "token_service", "encrypted_token", [b"v11" + CIPHERTEXT])
        write(tokens + "-wal", b"")
        account = os.path.join(config, "fresh", "Default", "Login Data For Account")
        secrets_db(account, "logins", "password_value", [b"v11" + CIPHERTEXT])
        os.makedirs(account + "-wal")
        # A real table, with a value no cookie is the size of and a column
        # that is an expression.
        odd = os.path.join(config, "odd", "Default")
        secrets_db(
            os.path.join(odd, "Cookies"),
            "cookies",
            "encrypted_value",
            [b"v10" * (1 << 20)],
        )
        os.makedirs(odd, exist_ok=True)
        con = sqlite3.connect(os.path.join(odd, "Login Data"))
        con.execute(
            "CREATE TABLE logins (x, password_value BLOB AS (CAST('v10' || x AS BLOB)))"
        )
        con.execute("INSERT INTO logins (x) VALUES ('a')")
        con.commit()
        con.close()
        write(os.path.join(config, "odd", "Local State"), {"os_crypt": {}})
        write(os.path.join(odd, "Preferences"), {})
        for name in ("nocolumn", "slow", "fresh", "heavy"):
            write(os.path.join(config, name, "Local State"), {"os_crypt": {}})
            write(os.path.join(config, name, "Default", "Preferences"), {})
        write(os.path.join(latin, "Local State"), {"os_crypt": {}})
        write(os.path.join(latin, "Default", "Preferences"), {})
        seconds, cp.QUERY_SECONDS = cp.QUERY_SECONDS, 0.2
        try:
            started = time.monotonic()
            report = cp.collect()
            took = time.monotonic() - started
            table = run()
            late = cp.password_store(
                links, ["Default"], None, deadline=time.monotonic() - 1
            )
        finally:
            cp.QUERY_SECONDS = seconds
            sizes = (os.path.getsize(fresh), os.path.getsize(empty))
            writer.close()
        (fresh_store,) = [
            d["password_store"]
            for d in report["user_data_dirs"]
            if os.path.basename(d["user_data_dir"]) == "fresh"
        ]
        check(
            "password store: a table still only in a -wal file is unreadable, and says why",
            (
                sizes[0] > 0,
                sizes[1],
                fresh_store["on_disk"],
                fresh_store["wal_unread"],
                [
                    (u["file"], "no such table" in u["error"], "-wal" in u["error"])
                    for u in fresh_store["unreadable"]
                ],
            ),
            (
                True,
                0,
                "keyring",
                ["Default/Cookies", "Default/Login Data"],
                [("Default/Cookies", True, True)],
            ),
        )
        by_name = {
            os.path.basename(d["user_data_dir"]): d["password_store"]
            for d in report["user_data_dirs"]
        }
        check(
            "password store: a view with one slow step is refused, not waited for",
            (
                [u["error"].split(": ")[0] for u in by_name["heavy"]["unreadable"]],
                took < 10,
            ),
            (["ValueError"], True),
        )
        check(
            "password store: an oversized value and a generated column are refused",
            (
                by_name["odd"]["on_disk"],
                sorted(
                    (u["file"], u["error"].split(": ")[0])
                    for u in by_name["odd"]["unreadable"]
                ),
            ),
            (
                None,
                [
                    ("Default/Cookies", "DataError"),
                    ("Default/Login Data", "ValueError"),
                ],
            ),
        )
        seconds, cp.REPORT_READ_SECONDS = cp.REPORT_READ_SECONDS, -1
        try:
            hurried = cp.collect()
        finally:
            cp.REPORT_READ_SECONDS = seconds
        check(
            "password store: a report out of time reads no database, and says so",
            {
                u["error"].split(": ")[0]
                for d in hurried["user_data_dirs"]
                for u in d["password_store"]["unreadable"]
            },
            {"TimeoutError"},
        )
        check(
            "password store: a database reached under six profile names is counted once",
            (by_name["links"]["values"]["basic"], by_name["links"]["unreadable"]),
            (1, []),
        )
        check(
            "password store: no database is started once the report's time is used up",
            (
                late["on_disk"],
                [(u["file"], u["error"].split(": ")[0]) for u in late["unreadable"]],
            ),
            (None, [("Default/Cookies", "TimeoutError")]),
        )
        check(
            "password store: a lost column, an endless view and a non-UTF-8 path",
            {
                os.fsencode(os.path.basename(d["user_data_dir"])): (
                    d["password_store"]["on_disk"],
                    d["password_store"]["values"]["other"],
                    [
                        u["error"].split(": ")[0]
                        for u in d["password_store"]["unreadable"]
                    ],
                    [p["dir"] for p in d["profiles"]],
                )
                for d in report["user_data_dirs"]
                if os.path.basename(d["user_data_dir"])
                not in ("fresh", "heavy", "links", "odd")
            },
            {
                b"nocolumn": (None, 0, ["OperationalError"], ["Default"]),
                b"slow": (None, 0, ["ValueError"], ["Default"]),
                b"caf\xe9": ("keyring", 0, [], ["Default"]),
            },
        )
        check(
            "password store: each unreadable database is named under the table",
            sorted(
                n.split(": ")[1]
                for n in table.splitlines()
                if n.startswith("Could not read")
            ),
            ["Default/Cookies"] * 5 + ["Default/Login Data"],
        )


LOCK_HOST = "test-host-01"  # hyphens, as real hostnames have


def test_singleton_lock():
    home = tempfile.mkdtemp(dir=TMP)
    proc = os.path.join(home, "proc")
    chrome = os.path.join(home, "chrome")

    def process(pid, exe, cmdline, status="", fds=True, state="S"):
        os.makedirs(os.path.join(proc, pid, "fd") if fds else os.path.join(proc, pid))
        os.symlink(exe, os.path.join(proc, pid, "exe"))
        os.symlink(home, os.path.join(proc, pid, "cwd"))
        write(os.path.join(proc, pid, "cmdline"), cmdline)
        write(os.path.join(proc, pid, "environ"), f"HOME={home}\0")
        write(os.path.join(proc, pid, "status"), f"Name:\tx\n{status}")
        # The name may hold anything, brackets and spaces included.
        write(os.path.join(proc, pid, "stat"), f"{pid} (a) b) {state} 1 1 1 0")

    def browser(pid, name, status="", exe="/opt/google/chrome/chrome"):
        udd = os.path.join(chrome, name)
        process(pid, exe, f"{exe}\0--user-data-dir={udd}\0", status)

    def directory(name, target=None):
        udd = os.path.join(chrome, name)
        user_data_dir(udd, {"Default": ({"name": name}, {})})
        if target is not None:
            os.symlink(target, os.path.join(udd, "SingletonLock"))
        return udd

    directory("none")
    directory("live", f"{LOCK_HOST}-100")
    directory("dead", f"{LOCK_HOST}-999")
    directory("reused", f"{LOCK_HOST}-400")
    # Pid 100 is a live browser here, which says nothing about another host.
    directory("otherhost", "other-host-100")
    directory("nolock")
    directory("mismatch", f"{LOCK_HOST}-201")
    directory("sandboxed", f"{LOCK_HOST}-2")
    directory("garbage", "garbage")
    write(os.path.join(directory("file"), "SingletonLock"), f"{LOCK_HOST}-100")
    browser("100", "live")
    browser("200", "mismatch")
    browser("300", "nolock")
    # The headless shell takes no lock: for it, none is normal.
    directory("shell")
    browser("350", "shell", exe="/opt/cft/chrome-headless-shell")
    directory("shell2")  # the same binary as a Chromium build names it
    browser("360", "shell2", exe="/opt/chromium/headless_shell")
    process("400", "/usr/bin/python3", "python3\0")
    # A browser in its own pid namespace names its inner pid in the lock.
    browser("500", "sandboxed", "NSpid:\t500\t2\n")
    # A browser this tool does not know by name: the kernel says it is there.
    held = directory("held", f"{LOCK_HOST}-700")
    process("700", "/opt/other/browser", "/opt/other/browser\0")
    os.symlink("/dev/null", os.path.join(proc, "700", "fd", "0"))
    os.symlink(
        os.path.join(held, "Default", "LOCK"), os.path.join(proc, "700", "fd", "5")
    )
    # The pid went to a child of the very browser on the directory.
    child = directory("child", f"{LOCK_HOST}-801")
    browser("800", "child")
    process(
        "801", "/opt/google/chrome/chrome", "/opt/google/chrome/chrome --type=renderer"
    )
    # Another user's process: it exists, and nothing about it can be read.
    directory("hidden", f"{LOCK_HOST}-410")
    process("410", "/usr/bin/python3", "python3\0", fds=False)
    # A process that has exited and not yet been collected by its parent.
    directory("zombie", f"{LOCK_HOST}-420")
    process("420", "/usr/bin/python3", "", state="Z")
    # A browser in a pid namespace that was not connected with its directory
    # (its executable is not one known by name): the lock holds its inner pid,
    # which here is nobody, or somebody else.
    nsheld = directory("nsheld", f"{LOCK_HOST}-7")
    process("900", "/app/extra/browser", "/app/extra/browser\0", "NSpid:\t900\t7\n")
    # Pid 7 in some other sandbox, with nothing open here: not the holder.
    process("899", "/app/other/thing", "/app/other/thing\0", "NSpid:\t899\t7\n")
    seven = directory("seven", f"{LOCK_HOST}-7")
    # A process whose first thread has exited is a zombie by its state only.
    directory("threads", f"{LOCK_HOST}-430")
    process("430", "/usr/bin/python3", "python3\0", fds=False, state="Z")
    for task in ("430", "431"):
        os.makedirs(os.path.join(proc, "430", "task", task))
    os.symlink(
        os.path.join(nsheld, "Default", "LOCK"), os.path.join(proc, "900", "fd", "5")
    )
    # A known browser on the directory, and the lock names another program
    # with a file open there: that is a mismatch, not a second holder.
    both = directory("heldbrowser", f"{LOCK_HOST}-610")
    browser("600", "heldbrowser")
    process("610", "/usr/bin/sqlite3", "sqlite3\0")
    os.symlink(
        os.path.join(both, "Default", "LOCK"), os.path.join(proc, "610", "fd", "5")
    )
    # Link text is whatever its author wrote.
    directory("hostile", "x\nFORGED NOTE\x1b[2J\x07 | `c` <b>-9")
    os.symlink(
        os.path.join(child, "Default", "LOCK"), os.path.join(proc, "801", "fd", "5")
    )

    running = cp.running_browsers(proc)

    def lock(name, **kw):
        udd = os.path.join(chrome, name)
        kw.setdefault("hostname", LOCK_HOST)
        return cp.singleton_lock(udd, running.get(udd), proc, **kw)

    def brief(name, **kw):
        got = lock(name, **kw)
        return got["state"], got["hostname"], got["pid"], got["pid_alive"]

    check(
        "lock: none",
        (brief("none"), lock("none")["target"]),
        (("none",) + (None,) * 3, None),
    )
    check(
        "lock: live, names the browser found on the directory",
        (brief("live"), lock("live")["target"]),
        (("live", LOCK_HOST, 100, True), f"{LOCK_HOST}-100"),
    )
    check("lock: stale, pid dead", brief("dead"), ("stale", LOCK_HOST, 999, False))
    check(
        "lock: stale, pid reused by something that is not a browser here",
        (brief("reused"), "/usr/bin/python3" in lock("reused")["detail"]),
        (("stale", LOCK_HOST, 400, True), True),
    )
    check(
        "lock: another host's pid is not judged",
        brief("otherhost"),
        ("other_host", "other-host", 100, None),
    )
    check(
        "lock: hostname with hyphens splits at the last one",
        brief("otherhost", hostname="other-host"),
        ("stale", "other-host", 100, True),
    )
    check(
        "lock: browser running with no lock",
        brief("nolock"),
        ("missing", None, None, None),
    )
    check(
        "lock: browser running, lock names a different pid",
        (brief("mismatch"), "pid 200" in lock("mismatch")["detail"]),
        (("mismatch", LOCK_HOST, 201, False), True),
    )
    check(
        "lock: live through the browser's pid namespace",
        brief("sandboxed"),
        ("live", LOCK_HOST, 2, True),
    )
    check(
        "lock: held by a running process with files open in the directory",
        (brief("held"), "/opt/other/browser" in lock("held")["detail"]),
        (("held", LOCK_HOST, 700, True), True),
    )
    check(
        "lock: pid reused by a child of the browser on the directory",
        brief("child"),
        ("mismatch", LOCK_HOST, 801, True),
    )
    check(
        "lock: a running pid that cannot be inspected is not called stale",
        (brief("hidden"), "could not be inspected" in lock("hidden")["detail"]),
        (("held", LOCK_HOST, 410, True), True),
    )
    # ... unless it is another user's: that user cannot have made the link.
    real_owner = cp.owner
    cp.owner = lambda p: 0 if p.endswith("/410") else real_owner(p)
    try:
        got = (brief("hidden"), "another user's" in lock("hidden")["detail"])
    finally:
        cp.owner = real_owner
    check(
        "lock: a pid that now belongs to another user is stale",
        got,
        (("stale", LOCK_HOST, 410, True), True),
    )
    check(
        "lock: a zombie holds nothing",
        (brief("zombie"), "is not running" in lock("zombie")["detail"]),
        (("stale", LOCK_HOST, 420, False), True),
    )
    check(
        "lock: a pid that is the holder's inside its own namespace is held, not stale",
        (brief("nsheld"), "pid 900" in lock("nsheld")["detail"]),
        (("held", LOCK_HOST, 7, True), True),
    )
    check(
        "lock: another sandbox's process with the same inner pid is not the holder",
        (brief("seven"), cp.namespaced_holder(7, seven, proc)),
        (("stale", LOCK_HOST, 7, False), None),
    )
    check(
        "lock: a process whose first thread exited while others run is not a zombie",
        (brief("threads"), cp.exited(os.path.join(proc, "430"))),
        (("held", LOCK_HOST, 430, True), False),
    )
    check(
        "lock: the process state is read past a name with brackets and spaces",
        (
            cp.exited(os.path.join(proc, "420")),
            cp.exited(os.path.join(proc, "410")),
            cp.exited(os.path.join(proc, "12345")),
        ),
        (True, False, True),
    )
    detail = lock("heldbrowser")["detail"]
    check(
        "lock: a known browser plus another holder is a mismatch naming both",
        (brief("heldbrowser"), "pid 600" in detail, "pid 610" in detail),
        (("mismatch", LOCK_HOST, 610, True), True, True),
    )
    check(
        "lock: regular file is malformed",
        brief("file"),
        ("malformed", None, None, None),
    )
    targets = ["garbage", "-100", f"{LOCK_HOST}-", f"{LOCK_HOST}-abc", f"{LOCK_HOST}-0"]
    got = []
    for n, target in enumerate(targets):
        directory(f"garbage{n}", target)
        made = lock(f"garbage{n}")
        got.append((made["state"], made["target"], made["pid"]))
    check(
        "lock: link that is not <hostname>-<pid> is malformed",
        got,
        [("malformed", t, None) for t in targets],
    )
    directory("bytes", os.fsdecode(b"\xff\xfe-12"))
    lock("bytes")["target"].encode("utf-8")  # must be printable
    check("lock: undecodable link target", brief("bytes")[0], "other_host")

    def refuse(path):
        raise PermissionError(13, "Permission denied", path)

    real_readlink, os.readlink = os.readlink, refuse
    try:
        unreadable = lock("live")
    finally:
        os.readlink = real_readlink
    check(
        "lock: unreadable",
        (unreadable["state"], "Permission denied" in unreadable["detail"]),
        ("unreadable", True),
    )
    # The default hostname is this machine's, whatever it is.
    here = directory("here", f"{cp.socket.gethostname()}-999")
    check(
        "lock: hostname defaults to this machine's",
        cp.singleton_lock(here, None, proc)["state"],
        "stale",
    )
    shutil.rmtree(here)

    def snapshot():
        seen = {}
        for path in glob.glob(os.path.join(chrome, "*", "SingletonLock")):
            st = os.lstat(path)
            if os.path.islink(path):
                content = os.readlink(path)
            else:
                with open(path) as f:
                    content = f.read()
            seen[path] = (content, st.st_ino, st.st_mtime_ns, st.st_mode)
        return seen

    def run(*argv):
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            sys.argv = ["chrome-profiles.py", *argv]
            cp.main()
        return text.getvalue()

    def fake_lock(udd, found):
        return real_lock(udd, found, proc, LOCK_HOST)

    saved = {k: os.environ.get(k) for k in ("HOME", "XDG_CONFIG_HOME")}
    os.environ["HOME"] = home
    os.environ.pop("XDG_CONFIG_HOME", None)
    real_running, cp.running_browsers = cp.running_browsers, lambda: running
    real_lock = cp.singleton_lock
    cp.singleton_lock = fake_lock
    before = snapshot()
    try:
        table, markdown = run(), run("--format", "markdown")
        report = json.loads(run("--json"))
    finally:
        cp.running_browsers, cp.singleton_lock = real_running, real_lock
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    states = {
        os.path.basename(d["user_data_dir"]): d["singleton_lock"]["state"]
        for d in report["user_data_dirs"]
    }
    check(
        "lock: every lock is still there, unchanged, after all three outputs",
        (snapshot() == before, len(before), len(states)),
        (True, 23, 27),
    )
    check(
        "lock: json has a singleton_lock per user-data-dir",
        (
            {k: v for k, v in states.items() if not k.startswith("garbage")},
            sorted(report["user_data_dirs"][0]["singleton_lock"]),
        ),
        (
            {
                "none": "none",
                "live": "live",
                "dead": "stale",
                "reused": "stale",
                "otherhost": "other_host",
                "nolock": "missing",
                "shell": "none",
                "shell2": "none",
                "mismatch": "mismatch",
                "sandboxed": "live",
                "held": "held",
                "hidden": "held",
                "zombie": "stale",
                "nsheld": "held",
                "seven": "stale",
                "threads": "held",
                "heldbrowser": "mismatch",
                "hostile": "other_host",
                "child": "mismatch",
                "file": "malformed",
                "bytes": "other_host",
            },
            ["detail", "hostname", "pid", "pid_alive", "state", "target"],
        ),
    )

    def cell(text, name, sep):
        """The running column of the row naming chrome/<name>."""
        rows = [r.strip(sep).split(sep) for r in text.splitlines() if sep in r]
        (row,) = [r for r in rows if r[0].strip(" `") == f"~/chrome/{name}"]
        return row[3].strip()

    want = {
        "none": "no",
        "live": "pid 100",
        "sandboxed": "pid 500",
        "dead": "no, STALE LOCK",
        "reused": "no, STALE LOCK",
        "otherhost": "no, lock: other host",
        "nolock": "pid 300, NO LOCK",
        "shell": "pid 350",
        "mismatch": "pid 200, LOCK MISMATCH",
        "child": "pid 800, LOCK MISMATCH",
        "held": "no, lock held",
        "file": "no, lock malformed",
    }
    for kind, text, sep in (("table", table, "│"), ("markdown", markdown, "|")):
        check(
            f"lock: {kind} flags it in the running column, and only when abnormal",
            {name: cell(text, name, sep) for name in want},
            want,
        )
        notes = text.split("\n\n", 1)[1].splitlines()
        check(
            f"lock: {kind} has one note per abnormal lock, none for a normal or stale one",
            sorted(
                n.split(":")[0].rpartition("/")[2] for n in notes if n.startswith("~/")
            ),
            sorted(k for k, v in states.items() if v not in ("none", "live", "stale")),
        )
        check(
            f"lock: {kind} counts the stale locks in one line, after the others",
            [n for n in notes if "stale" in n],
            [notes[-1]],
        )
        check(
            f"lock: {kind} stale line gives the number and names no directory",
            (notes[-1].split(" ")[0], "chrome/" in notes[-1]),
            (str(list(states.values()).count("stale")), False),
        )
        check(
            f"lock: {kind} does not offer to clean anything",
            [w for w in ("remov", "delet", "clean", "unlink") if w in text.lower()],
            [],
        )
    check(
        "lock: link text cannot add a line or reach the terminal raw",
        [
            (
                "\x1b" in text or "\x07" in text,
                [n for n in text.splitlines() if n.startswith("FORGED")],
                "x FORGED NOTE [2J" in text,
            )
            for text in (table, markdown)
        ],
        [(False, [], True)] * 2,
    )
    check(
        "lock: table lines still all the same width",
        len({cp.width(line) for line in table.split("\n\n")[0].splitlines()}),
        1,
    )
    by_name = {
        os.path.basename(d["user_data_dir"]): d for d in report["user_data_dirs"]
    }
    # A directory none of whose profiles is on disk has no row in the table,
    # so nothing "above" would say which directory its stale lock is in.
    rowless = {**by_name["reused"], "profiles": [{"dir": "Default", "exists": False}]}
    got = cp.lock_notes(
        {"user_data_dirs": [rowless, by_name["dead"], by_name["held"], rowless]}
    )
    check(
        "lock: a stale lock with no row in the table is named, not counted",
        [n.rpartition("/chrome/")[2].split(":")[0].split(" ")[0] for n in got],
        ["reused", "dead", "held", "reused"],
    )
    got = cp.lock_notes(
        {"user_data_dirs": [by_name["dead"], rowless, by_name["held"], by_name["dead"]]}
    )
    check(
        "lock: the count is of the stale locks the table shows, and comes last",
        [n.rpartition("/chrome/")[2].split(":")[0].split(" ")[0] for n in got],
        ["reused", "held", "2"],
    )
    check(
        "lock: a lone stale lock keeps its own note, saying what it names and why",
        [
            n.rpartition("/chrome/")[2]
            for n in cp.lock_notes(
                {"user_data_dirs": [by_name["live"], by_name["dead"]]}
            )
        ],
        [
            f"dead: SingletonLock is stale: it names {LOCK_HOST}-999, and pid 999 is not running."
        ],
    )
    check(
        "lock: json still says what each stale lock names",
        by_name["dead"]["singleton_lock"]["detail"],
        f"it names {LOCK_HOST}-999, and pid 999 is not running",
    )


if __name__ == "__main__":
    os.makedirs(os.path.join(os.path.dirname(HERE), "tmp"), exist_ok=True)
    TMP = tempfile.mkdtemp(
        prefix="test-chrome-profiles-", dir=os.path.join(os.path.dirname(HERE), "tmp")
    )
    try:
        test_parse_cmdline()
        test_leveldb()
        test_report()
        test_hostile()
        test_password_store()
        test_password_store_hostile()
        test_singleton_lock()
    finally:
        shutil.rmtree(TMP)
    print(f"\n{len(FAILED)} failed" if FAILED else "\nall passed")
    sys.exit(1 if FAILED else 0)
