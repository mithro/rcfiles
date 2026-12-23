#!/usr/bin/env python3
"""Tests for tab completion: bin/claude-complete and bash/completion/*.

Self-contained / stdlib-only — run with:
    uv run python bin/test_completions.py
Exits non-zero if any case fails; prints one line per case.

Three layers, each skipped (not failed) when what it needs is absent, so the
suite is useful both in CI (no claude, no tmux) and on a real machine:

  1. the engine against *fixture* help text      — always runs
  2. the engine against the installed binaries   — needs claude / claude-teleport
  3. real bash driving the completion functions  — needs bash-completion

Layer 2 is the one that answers "is every option offered?": it compares the
candidates with every `--flag` the binary's own --help mentions.
"""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
BASH_COMPLETION = "/usr/share/bash-completion/bash_completion"


def _load():
    loader = SourceFileLoader("claude_complete", os.path.join(HERE, "claude-complete"))
    spec = importlib.util.spec_from_loader("claude_complete", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


cc = _load()

RESULTS = {"pass": 0, "fail": 0, "skip": 0}


def check(name, ok, detail=""):
    RESULTS["pass" if ok else "fail"] += 1
    print(
        f"{'PASS' if ok else 'FAIL'}  {name}"
        + (f"\n      {detail}" if detail and not ok else "")
    )


def skip(name, why):
    RESULTS["skip"] += 1
    print(f"SKIP  {name} ({why})")


# --------------------------------------------------------------------------
# Layer 1: fixtures
# --------------------------------------------------------------------------

ROOT_HELP = """\
Usage: claude [options] [command] [prompt]

Claude Code - starts an interactive session by default

Arguments:
  prompt                                Your prompt

Options:
  --add-dir <directories...>            More directories Claude can access
  --allowedTools, --allowed-tools <tools...>
      Comma or space-separated list of tool names to allow (e.g. "Bash(git *)
      Edit")
  -d, --debug [filter]                  Enable debug mode with optional category
                                        filtering (e.g., --debug=hooks,mcp)
  --effort <level>                      Effort level for the current session
                                        (low, medium, high, xhigh, max)
  --fallback-model <model>              Models to fall back to
                                        (comma-separated, in order). Tried again.
  -h, --help                            Display help for command
  --model <model>                       Model for the current session.
  --output-format <format>              Output format (only works with --print):
                                        "text" (default), "json" (single
                                        result), or "stream-json" (realtime
                                        streaming) (choices: "text", "json",
                                        "stream-json")
  -p, --print                           Print response and exit (useful for
                                        pipes).
  -r, --resume [value]                  Resume a conversation by session ID
  --settings <file-or-json>             Settings file or JSON string
  --plugin-dir <path>                   Load a plugin from a directory
                                        (repeatable: --plugin-dir A --plugin-dir
                                        B.zip) (default: [])

Commands:
  agents [options]                      Manage background agents
  attach <id|name>                      Open a background session
  install [options] [target]            Install the Claude Code native build.
  mcp                                   Configure and manage MCP servers
  plugin|plugins                        Manage Claude Code plugins
  update|upgrade                        Check for updates
"""

MCP_HELP = """\
Usage: claude mcp [options] [command]

Options:
  -h, --help                            Display help for command

Commands:
  add [options] <name> <commandOrUrl> [args...]
      Add an MCP server
  get <name>                            Get details about an MCP server.
  help [command]                        display help for command
"""

MCP_ADD_HELP = """\
Usage: claude mcp add [options] <name> <commandOrUrl> [args...]

Examples:
  # Add HTTP server:
  claude mcp add --transport http sentry https://mcp.sentry.dev/mcp

Options:
  -e, --env <env...>           Set environment variables (e.g. -e KEY=value)
  -s, --scope <scope>          Configuration scope (local, user, or project)
                               (default: "local")
  -t, --transport <transport>  Transport type (stdio, sse, http). Defaults to
                               stdio.
"""

AGENTS_HELP = """\
Usage: claude agents [options]

Options:
  --effort <level>                      Default effort level for sessions
                                        dispatched from agent view
  --json                                Print active sessions
"""


FIXTURE_PAGES = {
    (): ROOT_HELP,
    ("mcp",): MCP_HELP,
    ("mcp", "add"): MCP_ADD_HELP,
    ("agents",): AGENTS_HELP,
}


class FakeHelp:
    """Stands in for ClaudeHelp: fixture text instead of running claude."""

    def get(self, chain):
        return cc.parse_help(FIXTURE_PAGES.get(tuple(chain), ""))


def claude(*words):
    """Complete the last word of `claude <words>`; return (values, directives)."""
    line = ["claude", *words]
    reply = cc.complete_claude(line, len(line) - 1, "/nonexistent", FakeHelp())
    return [v for v, _ in reply.items], reply.directives


def test_fixtures():
    opts, cmds = cc.parse_help(ROOT_HELP)
    names = [n for o in opts for n in o.names]
    check(
        "parse: aliased option on a wrapped line",
        "--allowed-tools" in names and "--allowedTools" in names,
    )
    check("parse: short + long", "-r" in names and "--resume" in names)
    check("parse: command aliases", ["plugin", "plugins"] in [c.names for c in cmds])
    by = {o.names[-1]: o for o in opts}
    check(
        "choices: exact (choices: ...)",
        by["--output-format"].choices == ["text", "json", "stream-json"],
    )
    check(
        "choices: prose list",
        by["--effort"].choices == ["low", "medium", "high", "xhigh", "max"],
    )
    check(
        "choices: prose with spaces is not a list", by["--fallback-model"].choices == []
    )
    check("choices: (default: []) is not a list", by["--plugin-dir"].choices == [])
    check("choices: flags never have any", by["--print"].choices == [])
    add_opts, _ = cc.parse_help(MCP_ADD_HELP)
    scope = next(o for o in add_opts if "--scope" in o.names)
    check("choices: 'a, b, or c'", scope.choices == ["local", "user", "project"])
    check(
        "parse: Examples: section is not options",
        all(o.names[0].startswith("-") for o in add_opts) and len(add_opts) == 3,
    )

    v, _ = claude("")
    check(
        "root: subcommands incl. aliases",
        {"mcp", "plugin", "plugins", "upgrade"} <= set(v),
        v,
    )
    v, _ = claude("--")
    check("root: -- lists long options only", "--resume" in v and "-r" not in v, v)
    v, _ = claude("-")
    check("root: - lists short options too", "-r" in v and "--resume" in v, v)
    check(
        "value: choices",
        claude("--output-format", "")[0] == ["text", "json", "stream-json"],
    )
    check("value: --opt=value form", claude("--output-format=j")[0] == ["json"])
    check("value: short option", claude("--effort", "x")[0] == ["xhigh"])
    check("value: models", "opus" in claude("--model", "")[0])
    check("value: path-like arg -> @files", claude("--settings", "")[1] == ["@files"])
    check("value: dir-like arg -> @dirs", claude("--add-dir", "")[1] == ["@dirs"])
    check("variadic: keeps taking values", claude("--add-dir", "a", "")[1] == ["@dirs"])
    check(
        "variadic: ends at the next option",
        "opus" in claude("--add-dir", "a", "--model", "")[0],
    )
    check(
        "optional arg: a following option is not its value",
        claude("--debug", "--eff")[0] == ["--effort"],
    )
    check("flag: does not swallow the next word", "mcp" in claude("-p", "")[0])
    v, _ = claude("mcp", "")
    check("subcommand: nested commands", v == ["add", "get", "help"], v)
    check(
        "subcommand: own options only",
        claude("mcp", "add", "--")[0] == ["--env", "--scope", "--transport"],
    )
    check(
        "subcommand: option value",
        claude("mcp", "add", "-t", "")[0] == ["stdio", "sse", "http"],
    )
    check(
        "subcommand: borrows root choices",
        claude("agents", "--effort", "")[0]
        == ["low", "medium", "high", "xhigh", "max"],
    )
    check("subcommand: help <command>", claude("mcp", "help", "")[0] == ["add", "get"])
    check(
        "positional: install target", claude("install", "")[0] == ["stable", "latest"]
    )
    check("after --: no options", claude("--", "--")[0] == [])

    r = cc.Reply("")
    r.add([("aaa", "first"), ("b", "second")])
    check(
        "render: descriptions when several",
        r.render(80) == ["aaa  (first)", "b    (second)"],
        r.render(80),
    )
    check(
        "render: descriptions can be turned off",
        r.render(80, describe=False) == ["aaa", "b"],
    )
    r = cc.Reply("a")
    r.add([("aaa", "first"), ("b", "second")])
    check(
        "render: a single candidate is the bare value",
        r.render(80) == ["aaa"],
        r.render(80),
    )
    r = cc.Reply("")
    r.add([("x" * 10, "y" * 200), ("z", "")])
    check(
        "render: clipped to the terminal width",
        all(len(ln) < 40 for ln in r.render(40)),
        r.render(40),
    )

    check(
        "munge: every non-alphanumeric",
        cc.munge("/home/t/a.b/.w_x") == "-home-t-a-b--w-x",
    )


def test_redirections():
    """Redirections are the shell's, not the command's: the parsers never see
    them, and the word after >, >>, <, <>, >| or &> completes as a file."""
    S = cc.strip_redirections

    check("redirect: > takes a file", S(["c", ">", ""], 2) == (["c", ""], 1, "@files"))
    check(
        "redirect: a partial target stays the word being completed",
        S(["c", ">", "par"], 2) == (["c", "par"], 1, "@files"),
    )
    check(
        "redirect: completing the bare operator appends a file",
        S(["c", ">"], 1) == (["c", ""], 1, "@files"),
    )
    for op in (">>", "<", "<>", ">|", "&>", "&>>"):
        got = S(["c", op, ""], 2)
        check(f"redirect: {op} takes a file", got == (["c", ""], 1, "@files"), got)
    check(
        "redirect: a finished redirection vanishes",
        S(["c", ">", "log", "--mo"], 3) == (["c", "--mo"], 1, None),
    )
    check(
        "redirect: a here-document's delimiter is free text",
        S(["c", "<<", ""], 2) == (["c", ""], 1, ""),
    )
    check(
        "redirect: a here-string is free text",
        S(["c", "<<<", ""], 2) == (["c", ""], 1, ""),
    )
    check(
        "redirect: a finished here-document vanishes",
        S(["c", "<<", "EOF", ""], 3, "c << EOF ") == (["c", ""], 1, None),
    )
    check(
        "redirect: <<- keeps its glued dash with the operator",
        S(["c", "<<", "-", "EOF", ""], 4, "c <<- EOF ") == (["c", ""], 1, None),
    )
    check(
        "redirect: an unglued dash after << is the delimiter",
        S(["c", "<<", "-", "EOF", ""], 4, "c << - EOF ") == (["c", "EOF", ""], 2, None),
    )
    check(
        "redirect: a digit glued to the operator is its file descriptor",
        S(["c", "2", ">", ""], 3, "c 2> ") == (["c", ""], 1, "@files"),
    )
    check(
        "redirect: an unglued digit is the command's own word",
        S(["c", "2", ">", ""], 3, "c 2 > ") == (["c", "2", ""], 2, "@files"),
    )
    check(
        "redirect: digits and operator in one word",
        S(["c", "2>", ""], 2) == (["c", ""], 1, "@files"),
    )
    check(
        "redirect: a quoted operator is an argument",
        S(["c", "'>'", "x"], 2) == (["c", "'>'", "x"], 2, None),
    )
    check(
        "redirect: an operator with its file in one word vanishes",
        S(["c", ">log", "--mo"], 2) == (["c", "--mo"], 1, None),
    )
    check(
        "redirect: ordinary words pass through",
        S(["c", "-p", "hi", ""], 3) == (["c", "-p", "hi", ""], 3, None),
    )
    check(
        "redirect: a cword past the end is clamped",
        S(["c", "foo"], 9) == (["c", "foo", ""], 2, None),
    )


def test_sessions():
    """Session listing against a throwaway CLAUDE_CONFIG_DIR."""
    old = cc.CONFIG_DIR
    with tempfile.TemporaryDirectory(dir=REPO) as tmp:
        cc.CONFIG_DIR = tmp
        try:
            a, b = (
                "aaaaaaaa-0000-4000-8000-000000000001",
                "bbbbbbbb-0000-4000-8000-000000000002",
            )
            for proj, sid, mtime, body in (
                ("-p1", a, 1000, '{"type":"ai-title","aiTitle":"older one"}\n'),
                (
                    "-p2",
                    b,
                    2000,
                    "x" * 100000
                    + '\n{"type":"custom-title","customTitle":"new \\"one\\""}\n',
                ),
            ):
                os.makedirs(os.path.join(tmp, "projects", proj), exist_ok=True)
                path = os.path.join(tmp, "projects", proj, sid + ".jsonl")
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(body)
                os.utime(path, (mtime, mtime))
            with open(
                os.path.join(tmp, "projects", "-p1", "not-a-session.jsonl"),
                "w",
                encoding="utf-8",
            ) as fh:
                fh.write("{}")
            got = cc.sessions("")
            check(
                "sessions: newest first, all projects",
                [s for s, _ in got] == [b, a],
                got,
            )
            check(
                "sessions: title from the transcript tail",
                got[0][1].endswith(': new "one"'),
                got[0][1],
            )
            check(
                "sessions: one project only",
                [s for s, _ in cc.sessions("", "-p1")] == [a],
            )
            check("sessions: prefix", [s for s, _ in cc.sessions("bbbb")] == [b])
            # A live session's registry name is user-chosen text: a newline in
            # it must not become an extra candidate line in the rendering.
            os.makedirs(os.path.join(tmp, "sessions"), exist_ok=True)
            with open(
                os.path.join(tmp, "sessions", "x.json"), "w", encoding="utf-8"
            ) as fh:
                json.dump({"sessionId": b, "name": "two\nlines"}, fh)
            desc = dict(cc.sessions(""))[b]
            check(
                "sessions: a newline in a live name cannot add a candidate",
                "\n" not in desc and "two lines" in desc,
                repr(desc),
            )
            r = cc.complete_resume(["claude-resume", ""], 1)
            check(
                "claude-resume: offers sessions unsorted",
                r.directives == ["@nosort"] and len(r.items) == 2,
            )
            r = cc.complete_resume(["claude-resume", a, ""], 2)
            check("claude-resume: takes one argument", r.items == [])
        finally:
            cc.CONFIG_DIR = old


# --------------------------------------------------------------------------
# Layer 2: the installed binaries
# --------------------------------------------------------------------------


def help_flags(text):
    return set(re.findall(r"(?<![\w-])--[a-z][\w-]*", text))


def test_live_claude():
    binary = shutil.which("claude")
    if not binary:
        return skip("live claude", "claude not installed")
    hlp = cc.ClaudeHelp(binary)
    root = hlp.text(())
    opts, cmds = hlp.get(())
    section = root[root.index("\nOptions:") : root.index("\nCommands:")]
    declared = set(
        re.findall(r"^  (?:-\w, )?(--[\w-]+)|, (--[\w-]+)", section, re.MULTILINE)
    )
    declared = {a or b for a, b in declared}
    reply = cc.complete_claude(["claude", "--"], 1, os.getcwd(), hlp)
    offered = {v for v, _ in reply.items}
    check(
        f"live claude: all {len(declared)} long options offered",
        declared <= offered,
        sorted(declared - offered),
    )
    check(
        "live claude: nothing offered that --help lacks",
        offered <= help_flags(root),
        sorted(offered - help_flags(root)),
    )
    reply = cc.complete_claude(["claude", ""], 1, os.getcwd(), hlp)
    offered = {v for v, _ in reply.items}
    listed = {n for c in cmds for n in c.names if len(n) > 1}
    check(
        f"live claude: all {len(listed)} subcommands offered",
        listed and listed <= offered,
        sorted(listed - offered),
    )
    # every subcommand's help page must parse into something or be option-less
    bad = []
    for c in cmds:
        text = hlp.text((c.names[0],))
        sub_opts, _ = hlp.get((c.names[0],))
        if "\nOptions:" in text and not sub_opts:
            bad.append(c.names[0])
    check("live claude: every subcommand help page parses", not bad, bad)
    multi = [o.names[-1] for o in opts if o.arg and len(o.choices) > 1]
    check(
        "live claude: value choices found",
        {"--permission-mode", "--output-format", "--effort"} <= set(multi),
        multi,
    )


def test_live_teleport():
    binary = shutil.which("claude-teleport")
    if not binary:
        return skip("live claude-teleport", "claude-teleport not installed")
    cobra = cc.Cobra(binary)

    def tp(*words):
        line = ["claude-teleport", *words]
        r = cc.complete_teleport(line, len(line) - 1, cobra)
        return [v for v, _ in r.items], r.directives

    # (--teleport is claude's own flag, which the help text only warns about)
    declared = help_flags(cc.run([binary, "--help"])) - {"--teleport"}
    offered = set(tp("--")[0])
    for sub in ("abandon", "list", "compare-config", "placeholder"):
        offered |= set(tp(sub, "--")[0])
    check(
        f"live teleport: all {len(declared)} documented flags offered",
        declared <= offered,
        sorted(declared - offered),
    )
    check("live teleport: --to/--from aliases", {"--to", "--from"} <= set(tp("--")[0]))
    check(
        "live teleport: alias found by prefix", tp("--fr")[0] == ["--from"], tp("--fr")
    )
    check("live teleport: short flags", "-v" in tp("-")[0])
    check("live teleport: subcommands", {"list", "status", "doctor"} <= set(tp("")[0]))
    check("live teleport: host flag -> @hosts", tp("--to", "")[1] == ["@hosts"])
    check(
        "live teleport: alias takes a value",
        tp("--via", "x", "--from", "")[1] == ["@hosts"],
    )
    check(
        "live teleport: --state values",
        tp("--state", "")[0] == ["auto", "running", "suspended", "idle"],
        tp("--state", ""),
    )
    check("live teleport: --state=prefix", tp("--state=r")[0] == ["running"])
    check("live teleport: bool flag takes no value", "list" in tp("--dry-run", "")[0])
    check(
        "live teleport: subcommand flags",
        "--host" in tp("list", "--")[0] and "--state" not in tp("list", "--")[0],
    )
    check("live teleport: doctor <host>", tp("doctor", "")[1] == ["@hosts"])
    check("live teleport: -o is nospace", "@nospace" in tp("-o", "")[1])


# --------------------------------------------------------------------------
# Layer 3: real bash
# --------------------------------------------------------------------------

BASH_DRIVER = r"""
source "$BC"
export PATH="$REPO/bin:$PATH"
source "$REPO/bash/completion/$FILE"
compopt() { :; }  # only legal while readline is driving a completion
COMP_WORDS=("$@")
COMP_CWORD=$(( $# - 1 ))
COMP_LINE=$LINE
COMP_POINT=${#COMP_LINE}
COMP_TYPE=9
COMP_KEY=9
spec=$(complete -p "$1") || exit 3
[[ $spec =~ -F\ ([^ ]+) ]] || exit 4
"${BASH_REMATCH[1]}" "$1" "${COMP_WORDS[COMP_CWORD]}" "${COMP_WORDS[COMP_CWORD-1]}"
printf '%s\n' "${COMPREPLY[@]}"
"""


def bash_complete(file, *words, cwd=None, line=None, env_extra=None):
    """Run the real completion function for `words` in a real bash; the last
    word is the one being completed. COMP_WORDS is given pre-split the way
    readline would split it; pass `line` when that differs from joining the
    words with spaces (`--effort=x` is the three words --effort = x)."""
    env = dict(
        os.environ,
        BC=BASH_COMPLETION,
        REPO=REPO,
        FILE=file,
        COLUMNS="200",
        LINE=line or " ".join(words),
        **(env_extra or {}),
    )
    p = subprocess.run(
        ["bash", "--norc", "--noprofile", "-c", BASH_DRIVER, "bash", *words],
        capture_output=True, text=True, timeout=60, env=env, cwd=cwd, check=False,
    )  # fmt: skip
    if p.returncode != 0 or p.stderr.strip():
        return [f"<rc={p.returncode} stderr={p.stderr.strip()[:300]}>"]
    return [ln for ln in p.stdout.splitlines() if ln]


def firsts(lines):
    return [ln.split()[0] for ln in lines]


def test_bash():
    if not os.path.exists(BASH_COMPLETION):
        return skip("bash layer", "bash-completion not installed")

    with tempfile.TemporaryDirectory(dir=REPO) as tmp:
        os.mkdir(os.path.join(tmp, "subdir"))
        open(os.path.join(tmp, "file.json"), "w").close()

        if shutil.which("claude"):
            got = bash_complete("claude", "claude", "--permission-m")
            check(
                "bash claude: single match is the bare option",
                got == ["--permission-mode"],
                got,
            )
            got = bash_complete("claude", "claude", "--perm")
            check(
                "bash claude: several matches carry descriptions",
                firsts(got) == ["--permission-mode", "--permission-prompts"]
                and "(" in got[0],
                got,
            )
            got = bash_complete("claude", "claude", "--effort", "")
            check("bash claude: option value", "xhigh" in got, got)
            # readline splits `--effort=x` into three words: --effort = x
            got = bash_complete(
                "claude", "claude", "--effort", "=", "x", line="claude --effort=x"
            )
            check(
                "bash claude: --opt=value replaces only the value",
                got == ["xhigh"],
                got,
            )
            got = bash_complete("claude", "claude", "--add-dir", "", cwd=tmp)
            check("bash claude: directory argument", got == ["subdir"], got)
            got = bash_complete("claude", "claude", "--settings", "", cwd=tmp)
            check(
                "bash claude: file argument",
                sorted(got) == ["file.json", "subdir"],
                got,
            )
            got = bash_complete("claude", "claude", "mcp", "")
            check(
                "bash claude: subcommands",
                {"add", "list", "remove"} <= set(firsts(got)),
                got,
            )
            got = bash_complete(
                "claude", "claude", "-p", "hi", ">", "", cwd=tmp,
                line="claude -p hi > ",
            )  # fmt: skip
            check(
                "bash claude: a redirection's target is a file",
                sorted(got) == ["file.json", "subdir"],
                got,
            )
            got = bash_complete(
                "claude", "claude", "<<", "", cwd=tmp, line="claude << "
            )
            check(
                "bash claude: a here-document's delimiter is not completed",
                got == [],
                got,
            )
            # The cursor touching the operator: readline's word is the
            # operator itself, and what it inserts lands after it.
            got = bash_complete("claude", "claude", ">", cwd=tmp, line="claude >")
            check(
                "bash claude: Tab touching > offers every file",
                sorted(got) == ["file.json", "subdir"],
                got,
            )
            got = bash_complete("claude", "claude", "2", ">", cwd=tmp, line="claude 2>")
            check(
                "bash claude: Tab touching 2> offers every file",
                sorted(got) == ["file.json", "subdir"],
                got,
            )
        else:
            skip("bash claude", "claude not installed")

        if shutil.which("claude-teleport"):
            got = bash_complete("claude-teleport", "claude-teleport", "--stat")
            check("bash teleport: loads via its symlink", got == ["--state"], got)
            got = bash_complete("claude-teleport", "claude-teleport", "--state", "sus")
            check("bash teleport: flag value", got == ["suspended"], got)
            # A controlled HOME pins that known hosts really are offered,
            # whatever this machine's own ~/.ssh holds.
            hosts_home = os.path.join(tmp, "hosthome")
            os.makedirs(os.path.join(hosts_home, ".ssh"))
            with open(
                os.path.join(hosts_home, ".ssh", "known_hosts"),
                "w",
                encoding="utf-8",
            ) as fh:
                fh.write(
                    "testhost-alpha ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAA"
                    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n"
                )
            got = bash_complete(
                "claude-teleport", "claude-teleport", "--to", "testhost-al",
                env_extra={"HOME": hosts_home},
            )  # fmt: skip
            check(
                "bash teleport: a known ssh host is offered",
                "testhost-alpha" in got,
                got,
            )
        else:
            skip("bash teleport", "claude-teleport not installed")

        # claude-resume through its symlink, against a throwaway config dir so
        # that a session really is offered (an empty answer would also be what
        # a shim that never found its helper returns).
        sid = "cccccccc-0000-4000-8000-000000000003"
        os.makedirs(os.path.join(tmp, "cfg", "projects", "-p"))
        open(os.path.join(tmp, "cfg", "projects", "-p", sid + ".jsonl"), "w").close()
        cfg = {"CLAUDE_CONFIG_DIR": os.path.join(tmp, "cfg")}
        got = bash_complete("claude-resume", "claude-resume", "cccc", env_extra=cfg)
        check("bash claude-resume: loads via its symlink", got == [sid], got)

        # A ':' in the word: readline replaces only what follows it.
        open(os.path.join(tmp, "foo:bar.json"), "w").close()
        if shutil.which("claude"):
            got = bash_complete(
                "claude", "claude", "--settings", "foo", ":", "b",
                cwd=tmp, line="claude --settings foo:b",
            )  # fmt: skip
            check(
                "bash claude: colon in a filename is not duplicated",
                got == ["bar.json"],
                got,
            )

        # The helper must stay silent whatever happens: here, a deleted cwd.
        gone = os.path.join(tmp, "gone")
        os.mkdir(gone)
        p = subprocess.run(
            ["bash", "-c", 'rmdir "$PWD" && exec "$0" 1 claude ""', os.path.join(HERE, "claude-complete")],
            capture_output=True, text=True, cwd=gone, check=False,
        )  # fmt: skip
        check(
            "helper: silent in a deleted directory",
            p.returncode == 0 and not p.stderr,
            p.stderr[-300:],
        )


def test_engine_robustness():
    check(
        "quote: spaces and metacharacters",
        cc.quote("my $(x);s") == r"my\ \$\(x\)\;s",
        cc.quote("my $(x);s"),
    )
    check(
        "quote: ordinary values untouched",
        cc.quote("a-b_c:1.2@x/y=z") == "a-b_c:1.2@x/y=z",
    )
    check(
        "dequote: backslash and open quote",
        [cc.dequote(w) for w in (r"my\ se", '"my se', "plain", "")]
        == ["my se", "my se", "plain", ""],
    )
    r = cc.Reply("")
    r.add(["my session", "@files"])
    r.directive("@nosort")
    check(
        "render: directives are out of band, values quoted",
        r.render() == ["\t@nosort", r"my\ session", "@files"],
        r.render(),
    )
    r = cc.Reply("")
    r.add(["a b"])
    r.directive("@files")
    check(
        "render: no double quoting alongside filenames",
        r.render() == ["\t@files", "a b"],
        r.render(),
    )

    # An error message from the binary is not a help page and is never cached.
    old = cc.CACHE_DIR
    with tempfile.TemporaryDirectory(dir=REPO) as tmp:
        cc.CACHE_DIR = os.path.join(tmp, "cache")
        try:
            fake = os.path.join(tmp, "claude")
            with open(fake, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\necho 'error: not logged in'\nexit 1\n")
            os.chmod(fake, 0o755)
            hlp = cc.ClaudeHelp(fake)
            check("cache: a failing binary yields nothing", hlp.get(()) == ([], []))
            check("cache: and nothing is written", not os.path.exists(cc.CACHE_DIR))
            with open(fake, "w", encoding="utf-8") as fh:
                fh.write(
                    "#!/bin/sh\nprintf 'Usage: claude\\n\\nOptions:\\n  --x  an option\\n'\n"
                )
            hlp = cc.ClaudeHelp(fake)
            check(
                "cache: a real help page is parsed",
                [o.names for o in hlp.get(())[0]] == [["--x"]],
            )
            check("cache: and written", os.path.isfile(os.path.join(hlp._dir, "_root")))
        finally:
            cc.CACHE_DIR = old


def test_bash_tmux():
    """tmux completion against a private, throwaway tmux server.

    TMUX_TMPDIR moves the default socket into a temp dir, so this never sees
    (or touches) anybody's real sessions and behaves the same in CI."""
    # Without bash-completion's >= 2.12 API the file must register nothing at
    # all: a sourced upstream would answer every <TAB> with "command not
    # found". This needs no bash-completion, so it runs even where the rest
    # of the layer is skipped.
    p = subprocess.run(
        ["bash", "--norc", "--noprofile", "-c",
         'source "$REPO/bash/completion/tmux"; complete -p tmux'],
        capture_output=True, text=True, timeout=30,
        env=dict(os.environ, REPO=REPO), check=False,
    )  # fmt: skip
    check(
        "bash tmux: registers nothing without the bash-completion API",
        p.returncode != 0
        and not p.stdout
        and p.stderr.strip().endswith("no completion specification"),
        f"rc={p.returncode} out={p.stdout!r} err={p.stderr!r}"[:200],
    )

    if not os.path.exists(BASH_COMPLETION):
        return skip("bash tmux", "bash-completion not installed")
    with open(BASH_COMPLETION, encoding="utf-8") as fh:
        if "_comp_initialize" not in fh.read():
            return skip("bash tmux", "bash-completion older than 2.12")
    if not shutil.which("tmux"):
        return skip("bash tmux", "tmux not installed")

    with tempfile.TemporaryDirectory(dir=REPO) as tmp:
        env = {k: v for k, v in os.environ.items() if k != "TMUX"}
        env["TMUX_TMPDIR"] = tmp
        extra = {"TMUX_TMPDIR": tmp, "TMUX": ""}

        def tmux(*args):
            p = subprocess.run(
                ["tmux", *args], capture_output=True, text=True, env=env, check=False
            )
            return p.returncode, p.stdout.split("\n")[:-1]

        def comp(*words, **kw):
            return bash_complete("tmux", "tmux", *words, env_extra=extra, **kw)

        rc, _ = tmux("new-session", "-d", "-s", "plain", "-x", "80", "-y", "24")
        if rc != 0:
            return skip("bash tmux", "cannot start a tmux server here")
        try:
            tmux("new-window", "-t", "plain")
            tmux("new-session", "-d", "-s", "my session", "-x", "80", "-y", "24")

            _, cmds = tmux("list-commands", "-F", "#{command_list_name}")
            got = comp("")
            check(
                f"bash tmux: all {len(cmds)} commands offered",
                cmds and set(cmds) <= set(got),
                sorted(set(cmds) - set(got))[:10],
            )
            got = comp("-")
            check(
                "bash tmux: global options", {"-L", "-S", "-f", "-V"} <= set(got), got
            )
            for name, typed in (("new-session", "new-session"), ("new-window", "neww")):
                _, usage = tmux("list-commands", name)
                usage = " ".join(usage)
                want = {
                    "-" + c for grp in re.findall(r"\[-(\w+)\]", usage) for c in grp
                }
                want |= set(re.findall(r"\[(-\w) ", usage))
                got = comp(typed, "-")
                check(
                    f"bash tmux: all {len(want)} options of {typed}",
                    want and want <= set(got),
                    sorted(want - set(got)),
                )

            # Values upstream leaves as a TODO, filled in by bash/completion/tmux.
            got = comp("attach", "-t", "pl")
            check("bash tmux: target-session", got == ["plain"], got)
            got = comp("select-window", "-t", "pl")
            check(
                "bash tmux: target-window offers session:window",
                got == ["plain:0", "plain:1"],
                got,
            )
            # readline splits `-t plain:` at the colon; only what follows is replaced
            got = comp(
                "select-window",
                "-t",
                "plain",
                ":",
                "",
                line="tmux select-window -t plain:",
            )
            check("bash tmux: target-window after the colon", got == ["0", "1"], got)
            got = comp(
                "select-pane",
                "-t",
                "plain",
                ":",
                "1.",
                line="tmux select-pane -t plain:1.",
            )
            check("bash tmux: target-pane", got == ["1.0"], got)
            got = comp(
                "kill-window",
                "-t",
                "plain",
                ":",
                "1",
                "-",
                line="tmux kill-window -t plain:1 -",
            )
            check(
                "bash tmux: options still parse after a colon target", "-a" in got, got
            )
            got = comp("select-window", "-t", "my")
            check(
                "bash tmux: a name with a space is offered escaped",
                got == [r"my\ session:0"],
                got,
            )
            # (an escaped space is not a word break: readline hands over one word)
            got = comp("select-window", "-t", "my\\ session")
            check(
                "bash tmux: and still completes once escaped",
                got == [r"my\ session:0"],
                got,
            )
            got = comp("set-option", "-g", "status-")
            check(
                "bash tmux: option names",
                {"status-left", "status-right"} <= set(got),
                got[:5],
            )
            got = comp("select-layout", "")
            check(
                "bash tmux: layout names",
                "tiled" in got and "even-horizontal" in got,
                got,
            )
            got = comp("bind-key", "-T", "")
            check("bash tmux: key tables", {"root", "prefix"} <= set(got), got)
            got = comp("source-file", "Makef", cwd=REPO)
            check(
                "bash tmux: upstream's own values still work (file)",
                got == ["Makefile"],
                got,
            )
        finally:
            tmux("kill-server")


if __name__ == "__main__":
    test_fixtures()
    test_redirections()
    test_sessions()
    test_live_claude()
    test_live_teleport()
    test_engine_robustness()
    test_bash()
    test_bash_tmux()
    print(
        f"\n{RESULTS['pass']} passed, {RESULTS['fail']} failed, {RESULTS['skip']} skipped"
    )
    sys.exit(1 if RESULTS["fail"] else 0)
