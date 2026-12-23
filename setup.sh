#!/bin/bash
# -*- coding: utf-8 -*-
# vim: set ts=4 sw=4 noet sts=4 ai:

set -e
set -x

# Setup git submodules. A step like the rest (run first by default) so that
# naming steps on the command line really runs only those.
function submodules {
	git submodule sync --recursive
	git submodule update --recursive --init
	git submodule foreach \
		git submodule update --recursive --init
}

# Convert git remote origin to SSH if it's using HTTPS
CURRENT_ORIGIN=$(git remote get-url origin)
if [[ "$CURRENT_ORIGIN" =~ ^https://github.com/(.*)$ ]]; then
	NEW_ORIGIN="git@github.com:${BASH_REMATCH[1]}"
	echo "Converting remote origin from HTTPS to SSH: $NEW_ORIGIN"
	git remote set-url origin "$NEW_ORIGIN"
fi

# Detect repository location and ensure ~/rcfiles symlink exists
# The repository can be at ~/github/mithro/rcfiles with ~/rcfiles as a symlink
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RCFILES_TARGET=~/github/mithro/rcfiles
RCFILES=~/rcfiles

# If we're running from ~/github/mithro/rcfiles and ~/rcfiles doesn't exist or isn't a symlink to the right place
if [ "$SCRIPT_DIR" = "$HOME/github/mithro/rcfiles" ]; then
	if [ ! -e "$RCFILES" ]; then
		echo "Creating symlink: $RCFILES -> $RCFILES_TARGET"
		ln -s "$RCFILES_TARGET" "$RCFILES"
	elif [ ! -L "$RCFILES" ] || [ "$(readlink -f "$RCFILES")" != "$RCFILES_TARGET" ]; then
		echo "Warning: $RCFILES exists but is not a symlink to $RCFILES_TARGET"
		echo "Please manually fix this before continuing."
		exit 1
	fi
fi

# Verify RCFILES directory exists and is accessible
if [ ! -d "$RCFILES" ]; then
	echo "Error: $RCFILES directory not found!"
	exit 1
fi

HOSTNAME=$(hostname -f)
DOMAIN=$(hostname -d)
# Like mithis.com or google.com
BASE_DOMAIN=$(hostname -f | sed -e's/.*\.\(.*\..*\)/\1/')
SHORT_HOSTNAME="${HOSTNAME%%.*}"

# Host role: default to a headless server. Physical desktops (where the real
# clipboard lives and the GUI/desktop bits are installed) opt out via a
# per-host include config/<short-hostname>.inc that sets SERVER=0.
#
# Role is a deliberate per-host policy, NOT auto-detected: e.g. desktop.buddy
# runs a display manager yet is a server, and Ubuntu desktops can lack the
# ubuntu-desktop metapackage -- so neither probe is reliable.
SERVER=1
HOST_INC="$RCFILES/config/$SHORT_HOSTNAME.inc"
if [ -f "$HOST_INC" ]; then
	echo "Loading per-host config: $HOST_INC"
	# The include is chosen by hostname at runtime, so there is no single file
	# for ShellCheck to follow. /dev/null tells it to stop trying (SC1090).
	# shellcheck source=/dev/null
	source "$HOST_INC"
fi

# linkit(DIRECTORY)
function linkit {
	if [ ! -d $RCFILES/$1 ]; then
		echo "Must be called with a directory to link up."
		exit 1
	fi

	for FP in "$RCFILES/$1"/*; do
		if [ ! -f "$FP" ]; then
			continue
		fi
		# Skip files with hyphens in the name
		if [[ "$(basename "$FP")" == *"-"* ]]; then
			continue
		fi

		F=`basename $FP`

		# Remove the old file
		rm -f ~/.$F

		# Generate a new file
		# FIXME: Check we are not overriding any local changes!
		TMP=~/.$F.tmp
		# BASE_DOMAIN/DOMAIN/HOSTNAME can expand to the same suffix (e.g.
		# BASE_DOMAIN == DOMAIN == mithis.com); append each part file once.
		SEEN_PARTS=" "
		for FILE_PART in "$FP-$BASE_DOMAIN" "$FP-$DOMAIN" "$FP-$HOSTNAME"; do
			case "$SEEN_PARTS" in
				*" $FILE_PART "*) continue ;;
			esac
			SEEN_PARTS="$SEEN_PARTS$FILE_PART "
			if [ -f $FILE_PART ]; then
				echo $FILE_PART "->" ~/.$F
				cat $FILE_PART >> $TMP
			fi
		done
		# Optional postfix: appended LAST, after host-specific parts (e.g.
		# config that must come after host overrides, like a plugin loader
		# that reads the final status-right). See docs spec section 4.
		if [ -f "$FP-postfix" ]; then
			echo "$FP-postfix" "->" ~/.$F
			cat "$FP-postfix" >> $TMP
		fi
		echo -n $FP "->" ~/.$F
		if [ -f $TMP ]; then
			echo " (generated)"
			cat $FP $TMP > ~/.$F
			rm $TMP || true
		else
			echo " (linked)"
			ln -s $FP ~/.$F
		fi
	done
}

function bin {
	mkdir -p ~/bin
	for FP in $RCFILES/bin/*; do
		F=`basename $FP`
		echo $FP "->" ~/bin/$F
		ln -sf $FP ~/bin/$F
	done
}

function bash_completions {
	# Symlink our completions into the XDG location bash-completion's lazy
	# loader (_completion_loader) checks first, ahead of the system directory:
	# each is loaded the first time its command is completed, so they cost
	# nothing at shell startup. See bash/completion/README.md.
	local DEST_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/bash-completion/completions"
	mkdir -p "$DEST_DIR"

	# -e so that the symlinked entries (claude-teleport -> claude) count, while
	# the upstream/ directory of vendored files does not.
	for FP in "$RCFILES"/bash/completion/*; do
		[ -e "$FP" ] && [ ! -d "$FP" ] || continue
		local NAME
		NAME=$(basename "$FP")

		# Skip helper scripts and docs — only command-named files are completions.
		case "$NAME" in
			update-*|README*|*.md) continue;;
		esac

		# No yielding to a same-named system file: ours wrap the system's when
		# it exists (see bash/completion/tmux) rather than duplicate it.
		echo "$FP -> $DEST_DIR/$NAME"
		ln -sf "$FP" "$DEST_DIR/$NAME"
	done
}

function ssh {
	mkdir -p ~/.ssh
	mkdir -p ~/.ssh/tmp
	if [ ! -e ~/.ssh/config ]; then
		ln -sf $RCFILES/ssh/config ~/.ssh/config
	fi
	if [ ! -e ~/.ssh/keys ]; then
		ln -sf $RCFILES/ssh/keys ~/.ssh/keys
	fi

	# Update the keys directory with something.
	#while true; do
	#	read -p "Get git ssh keys? " yn
	#	case $yn in
	#	[Yy]* )
	#		(
	#			cd $RCFILES
	#			# Clear out any old keys
	#			if [ ! -d ssh/keys/.git ]; then
	#				rm -rf ssh/keys || true
	#				git clone git+ssh://github.com/mithro/rcfiles-sshkeys.git ssh/keys
	#			fi
	#		)
	#		break;;
	#	[Nn]* )
	#		# Generate a local key if it doesn't exist
	#		if [ ! -f ~/.ssh/id_rsa ]; then
	#			ssh-keygen -t rsa -f ~/.ssh/id_rsa
	#		fi
	#		# Link up the misc_key and new_misc_key
	#		mkdir -p $RCFILES/ssh/keys
	#		ln -sf ~/.ssh/id_rsa $RCFILES/ssh/keys/misc_key
	#		ln -sf ~/.ssh/id_rsa $RCFILES/ssh/keys/new_misc_key
	#		break;;
	#	* ) echo "Please answer yes or no.";;
	#	esac
	#done

	# Fix key permissions
	if ls "$RCFILES"/ssh/keys/* > /dev/null; then
		chmod 600 "$RCFILES"/ssh/keys/*
	fi

	# Set up authorized keys if a server
	if [ $SERVER -eq 1 ]; then
		echo "Setting up authorized_keys for server..."

		# Download authorized keys from GitHub
		if curl -fsSL https://github.com/mithro.keys -o ~/.ssh/authorized_keys.tmp; then
			echo "Downloaded authorized_keys from github.com/mithro.keys"

			# Append local authorized_keys if it exists
			if [ -f $RCFILES/ssh/authorized_keys ]; then
				echo "Appending local authorized_keys"
				cat $RCFILES/ssh/authorized_keys >> ~/.ssh/authorized_keys.tmp
			fi

			# Append this host's own keys (ssh/authorized_keys.<short-hostname>).
			# The file is rebuilt from scratch on every run, so a key that only
			# one server should accept has to live here: the
			# claude-sessions-backup keys were added to big-storage by hand,
			# and the 2026-10-08 setup run silently removed all of them.
			HOST_KEYS="$RCFILES/ssh/authorized_keys.$(hostname -s)"
			if [ -f "$HOST_KEYS" ]; then
				echo "Appending $(basename "$HOST_KEYS")"
				cat "$HOST_KEYS" >> ~/.ssh/authorized_keys.tmp
			fi

			# Move to final location
			mv ~/.ssh/authorized_keys.tmp ~/.ssh/authorized_keys
			chmod 600 ~/.ssh/authorized_keys
			echo "authorized_keys setup complete"
		else
			echo "Warning: Failed to download from github.com/mithro.keys"
			# Fallback to local file if download fails
			if [ -f $RCFILES/ssh/authorized_keys ]; then
				echo "Using local authorized_keys as fallback"
				cat $RCFILES/ssh/authorized_keys >> ~/.ssh/authorized_keys
				chmod 600 ~/.ssh/authorized_keys
			else
				echo "Error: No authorized_keys available"
			fi
		fi
	fi
}

function apt_get {
	# apt_get ARGS...: `sudo apt-get ARGS` that never stops to ask. setup.sh
	# often runs with no one to answer (over ssh, stdin /dev/null), and a
	# question there is answered by end of file: dpkg then gives up and leaves
	# the package half configured, as systemd was on ten64.monarto on
	# 2026-12-24 over a locally changed /etc/systemd/system.conf. So: -y for
	# apt's own questions; for a configuration file, dpkg's own default
	# answers (keep one changed here, take the new one where it was not);
	# needrestart only lists what would want a restart.
	sudo env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l \
		apt-get -y \
		-o Dpkg::Options::=--force-confdef \
		-o Dpkg::Options::=--force-confold \
		"$@" < /dev/null
}

function apt_install_extra {
	# apt_install_extra PACKAGE...: install packages that are nice to have,
	# but only if that upgrades or removes nothing that is already installed.
	# On a host that follows testing or unstable a new package can need a
	# newer library or daemon: systemd-coredump took systemd itself from 262
	# to 263 (and restarted udev and resolved) on 2026-12-24. Or it can need
	# a renamed library, and apt -y removes the old one. When to upgrade the
	# system is the host's business, not a side effect of this script.
	# Never fails: it says why it did nothing instead.
	local pkg status missing=() plan upgrades
	for pkg in "$@"; do
		# One "ii " per architecture it is installed for ("ii ii " for a
		# Multi-Arch: same package on two).
		status=$(dpkg-query -W -f='${db:Status-Abbrev}' "$pkg" 2>&1) || true
		if [[ $status != "ii "* ]]; then
			missing+=("$pkg")
		fi
	done
	if [ ${#missing[@]} -eq 0 ]; then
		return 0
	fi
	# A simulation needs no root. "Inst NAME [OLD] (NEW ...)" is an upgrade
	# of an installed package (a new one has no [OLD]); "Remv NAME [OLD]" a
	# removal.
	if ! plan=$(apt-get -s install "${missing[@]}" < /dev/null); then
		echo "apt_install_extra: apt cannot install ${missing[*]}; skipped" >&2
		return 0
	fi
	upgrades=$(sed -n -e 's/^Inst \([^ ]*\) \[.*/\1/p' -e 's/^Remv \([^ ]*\).*/\1/p' <<< "$plan")
	if [ -n "$upgrades" ]; then
		echo "apt_install_extra: not installing ${missing[*]}: it would upgrade or remove" \
			"${upgrades//$'\n'/ }; install it after the next upgrade" >&2
		return 0
	fi
	apt_get install "${missing[@]}" ||
		echo "apt_install_extra: installing ${missing[*]} failed" >&2
}

function ppa {
	if [ ! -e /etc/apt/sources.list.d/mithro-personal-lucid.list ]; then
		while true; do
			read -p "Install personal PPA? " yn
			case $yn in
			[Yy]* )
				(
					# Needed for add-apt-repository
					sudo apt-get -y install python-software-properties
					sudo add-apt-repository ppa:mithro/personal
					sudo bash -c "cat >> /etc/apt/preferences" <<EOF
Explanation: Give the my personal PPA a higher priority than anything else
Package: *
Pin: release o=LP-PPA-mithro-personal
Pin-Priority: 2000
EOF
					sudo apt-get update
					sudo apt-get upgrade
				)
				break;;
			[Nn]* )
				break;;
			* ) echo "Please answer yes or no.";;
			esac
		done
	fi
}

function pkgs {
	apt_get install \
		ascii \
		bash-completion \
		bpython \
		curl \
		git \
		gnupg \
		htop \
		ipython3 \
		jq \
		kitty-terminfo \
		mosh \
		python3-dbus \
		python3-gi \
		shellcheck \
		tmux \
		zsh

	# Core dump capture for debugging ssh-agent-mux crashes (soft dependency)
	apt_install_extra systemd-coredump

#		iprint \

	if [ $SERVER -ne 1 ]; then
		apt_get install \
			gitk
	fi
}

function tmux_plugins {
	local TPM_INSTALL="$RCFILES/tmux/plugins/tpm/bin/install_plugins"
	if [ ! -x "$TPM_INSTALL" ]; then
		echo "Warning: tpm submodule missing; skipping tmux plugin install" >&2
		return 0
	fi

	# If a tmux server is already running it may predate the plugin
	# config; re-source so TMUX_PLUGIN_MANAGER_PATH is set on the server
	# BEFORE installing. Otherwise tpm falls back to its own parent dir
	# and clones plugins INSIDE this repo. A bare `tmux` (tpm's too) talks
	# to the server in $TMUX when run inside tmux (usually `tmux -L main`),
	# else to the default socket's: re-source that one, if it is running;
	# with no server, tmux would only print an error.
	if [ -n "${TMUX:-}" ] || [ -S "${TMUX_TMPDIR:-/tmp}/tmux-$(id -u)/default" ]; then
		tmux source-file ~/.tmux.conf || true
	fi

	# Headless install of @plugin entries into ~/.tmux/plugins/.
	# Needs network; failure is non-fatal -- install later with prefix+I.
	"$TPM_INSTALL" \
		|| echo "Warning: tmux plugin install failed (no network?)" >&2
}

# Regenerate ~/.tmux.conf and make the persistent tmux server
# (`tmux -L main`, tmux-server.service) read it. The full run links it with
# `linkit tmux` below and leaves running servers alone; run this step on its
# own after a change to tmux/tmux.conf*:
#   ./setup.sh tmux_conf
# Only `main` is reloaded: the other sockets are mostly throwaway servers
# that tests and review sessions start with their own settings, and loading
# this config (plugins included) into those could upset them. To reload every
# server, run bin/tmux-reload-config.
function tmux_conf {
	linkit tmux
	if command tmux -L main has-session; then
		command tmux -L main source-file ~/.tmux.conf \
			|| echo "Warning: tmux -L main could not read ~/.tmux.conf" >&2
	else
		# Usually no server is running, but has-session also fails on e.g. a
		# client/server version mismatch; its own error is printed above.
		echo "tmux -L main not reloaded (no server running?); a server reads ~/.tmux.conf when it starts"
	fi
}

function crontab {
	echo "Setting up crontab"
}

function ack {
    curl https://beyondgrep.com/ack-2.22-single-file > ~/bin/ack && chmod 0755 ~/bin/ack
}

function gh_install {
	# Install GitHub CLI (gh) from official repository.
	# NB: the function is deliberately NOT named `gh`. `command -v` resolves
	# shell functions before binaries, so a function named gh makes the guard
	# below always match itself and the install never runs.
	if command -v gh > /dev/null; then
		echo "gh is already installed, skipping..."
		return 0
	fi

	echo "Installing GitHub CLI (gh)..."

	# Add GitHub CLI repository
	sudo mkdir -p -m 755 /etc/apt/keyrings
	curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg | sudo tee /etc/apt/keyrings/githubcli-archive-keyring.gpg > /dev/null
	sudo chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg
	echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" | sudo tee /etc/apt/sources.list.d/github-cli.list > /dev/null

	# Update and install
	apt_get update
	apt_get install gh
}

function tmux_pkg {
	# Install the custom mithro tmux (a pinned upstream next-3.8 snapshot) from
	# our signed apt repo. It fixes the tmux 3.7b choose-tree blank-tree bug
	# (blank session picker whenever a session group has >=2 members). The version
	# 3.8~git...+welland1 sorts above the distro's 3.7b-1 and below a future
	# official 3.8-1, so apt upgrades to it now and cleanly hands back to Debian's
	# 3.8 once that lands.
	#
	# SERVER-only by policy: always-on hosts run the pinned custom tmux; laptops
	# (SERVER=0) keep the distro build. The repo base is picked at run time — the
	# welland apt-cacher-ng proxy when reachable (cached, on-net), else the public
	# GitHub Pages repo — so off-welland servers (e.g. desktop.buddy) work too.
	if [ $SERVER -ne 1 ]; then
		echo "tmux_pkg: SERVER=0 (laptop policy: keep distro tmux), skipping..."
		return 0
	fi
	# Idempotent: already on the welland build?
	if dpkg-query -W -f '${Version}' tmux | grep -q welland; then
		echo "tmux_pkg: mithro tmux already installed, skipping..."
		return 0
	fi

	# Each suite is a SEPARATE flat repository (the same version ships for
	# several Debian releases), so the suite is part of the path: the repo root
	# itself has no Release file and apt 404s on it.
	local suite
	suite="$(. /etc/os-release && echo "${VERSION_CODENAME:-trixie}")"

	# Prefer the welland proxy (cached); fall back to the public repo off-net.
	local base=https://apt-proxy.welland.mithis.com/tmux
	if ! curl -fsSL --max-time 6 -o /dev/null "$base/$suite/InRelease"; then
		base=https://mith.ro/tmux
	fi
	# Only suites we actually publish (trixie, sid) have a repo; anything else
	# (an Ubuntu server, a new Debian) keeps the distro tmux rather than
	# wedging apt with a source that 404s.
	if ! curl -fsSL --max-time 15 -o /dev/null "$base/$suite/InRelease"; then
		echo "tmux_pkg: no repo for suite '$suite' at $base, keeping distro tmux" >&2
		return 0
	fi
	echo "Installing mithro tmux from $base/$suite ..."

	sudo mkdir -p -m 755 /etc/apt/keyrings
	# tmux.gpg is a binary keyring, installed under the repository's name
	# (docs/conventions.md in mithro/apt-repo-action). curl -f fails on an
	# error instead of writing a page as the key.
	local key
	key="$(mktemp)"
	curl -fsSL -o "$key" "$base/tmux.gpg"
	sudo install -m 0644 "$key" /etc/apt/keyrings/tmux.gpg
	rm -f "$key"
	# deb822 source, matching the other welland mithro repos (dtbocfg, etc.).
	printf 'Types: deb\nURIs: %s/%s/\nSuites: ./\nComponents:\nSigned-By: /etc/apt/keyrings/tmux.gpg\n' "$base" "$suite" \
		| sudo tee /etc/apt/sources.list.d/tmux.sources > /dev/null
	# The keyring's name before the convention; nothing points at it now.
	sudo rm -f /etc/apt/keyrings/mithro-tmux.gpg

	# Non-fatal from here on. A newer tmux is an upgrade, not a prerequisite:
	# letting a repo outage abort setup.sh (set -e) would skip everything after
	# this point, including tmux_persistence and tmux_saver -- the units that
	# actually make tmux usable. Remove the source again so a broken repo does
	# not wedge every later apt-get on the machine.
	if ! apt_get update; then
		echo "tmux_pkg: apt-get update failed, keeping distro tmux" >&2
		sudo rm -f /etc/apt/sources.list.d/tmux.sources
		apt_get update || true
		return 0
	fi
	apt_get install tmux \
		|| echo "tmux_pkg: install failed, keeping distro tmux" >&2
}

function uv_install {
	# Install uv Python package manager from astral.sh
	# Check if uv is already installed
	if command -v uv > /dev/null; then
		echo "uv is already installed, skipping..."
		return 0
	fi

	echo "Installing uv..."
	# UV_NO_MODIFY_PATH: rcfiles puts ~/.local/bin on PATH itself
	# (bash/include/path, zsh/zshenv). Without it the installer appends a line
	# to ~/.bash_profile and ~/.zshenv, which are links into this checkout.
	curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh
}

function ssh_agent {
	# The local ssh-agent, as a lingering systemd --user service, on ALL hosts.
	# This is "the ssh-agent": on servers it sits behind ssh-agent-mux; on
	# laptops/desktops it is fronted by the tmux server (see tmux_persistence).
	# ssh-agent-start.sh binds ~/.ssh/agent/local.<pid>.sock and maintains the
	# stable ~/.ssh/agent/local.sock symlink that ssh/bin/ssh-add targets.
	mkdir -p ~/bin ~/.config/systemd/user ~/.ssh/agent

	# Linger so the agent (and the tmux server) survive between login sessions.
	loginctl enable-linger "$USER" || echo "Warning: loginctl enable-linger failed (may need sudo)" >&2

	ln -sf "$RCFILES/ssh/systemd/ssh-agent-start.sh" ~/bin/ssh-agent-start.sh
	ln -sf "$RCFILES/ssh/systemd/ssh-agent.service" ~/.config/systemd/user/ssh-agent.service
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user daemon-reload \
		|| echo "Warning: systemctl daemon-reload failed" >&2
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user enable ssh-agent.service \
		|| echo "Warning: systemctl enable ssh-agent.service failed" >&2
}

function ssh_agent_mux {
	# Install ssh-agent-mux from cached binary in repo
	local ARCH
	ARCH=$(dpkg --print-architecture)
	local CACHED_BIN="$RCFILES/ssh/bin/ssh-agent-mux-linux-${ARCH}"

	if [ ! -f "$CACHED_BIN" ]; then
		echo "Warning: No cached ssh-agent-mux binary for ${ARCH}, skipping"
		echo "To add support: $RCFILES/ssh/bin/update-ssh-agent-mux"
		return 0
	fi

	# On a server the mux is normally RUNNING from ~/bin/ssh-agent-mux, and cp
	# onto a running executable fails "Text file busy" -- aborting setup.sh
	# (set -e) on every rerun. install(1) unlinks the busy file and creates a
	# fresh one instead; the running mux keeps its old inode until restarted.
	if cmp -s "$CACHED_BIN" ~/bin/ssh-agent-mux; then
		echo "ssh-agent-mux already up to date"
	else
		echo "Installing ssh-agent-mux from repo cache..."
		install -m 755 "$CACHED_BIN" ~/bin/ssh-agent-mux
	fi

	# Set up config symlink
	mkdir -p ~/.config/ssh-agent-mux
	ln -sf "$RCFILES/ssh/ssh-agent-mux.toml" ~/.config/ssh-agent-mux/ssh-agent-mux.toml

	# Create agent socket directory
	mkdir -p ~/.ssh/agent

	# --- ssh-agent-mux SERVICE (servers only) ---
	# The mux aggregates the local agent + a forwarded agent into one socket.
	# On a laptop/desktop the local agent is fronted by the persistent tmux
	# server (tmux_persistence) and needs no mux. The local ssh-agent.service
	# itself is installed for ALL hosts by ssh_agent(), called before this.
	if [ $SERVER -eq 0 ]; then
		echo "Desktop host: skipping ssh-agent-mux service (tmux fronts the agent)"
		return 0
	fi

	# Install ssh-agent-mux service via its built-in installer
	# Requires XDG_RUNTIME_DIR for dbus access
	XDG_RUNTIME_DIR="/run/user/$(id -u)" ~/bin/ssh-agent-mux --install-service \
		|| echo "Warning: ssh-agent-mux --install-service failed" >&2

	# Install drop-in override (symlink directory so updates come from repo).
	# -n: on a rerun the link already exists and points at a directory; plain
	# -sf would follow it and drop a stray self-link INSIDE the repo dir.
	ln -sfn "$RCFILES/ssh/systemd/ross-williams-ssh-agent-mux.service.d" \
		~/.config/systemd/user/ross-williams-ssh-agent-mux.service.d

	# Reload and enable the mux service (ssh-agent.service is enabled by ssh_agent).
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user daemon-reload \
		|| echo "Warning: systemctl daemon-reload failed" >&2
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user enable \
		ross-williams-ssh-agent-mux.service \
		|| echo "Warning: systemctl enable failed" >&2
}

function clipboard_over_ssh {
	# Install clipboard-over-ssh from cached binary in repo
	local ARCH
	ARCH=$(dpkg --print-architecture)
	local CACHED_BIN="$RCFILES/ssh/bin/clipboard-over-ssh-linux-${ARCH}"

	if [ ! -f "$CACHED_BIN" ]; then
		echo "Warning: No cached clipboard-over-ssh binary for ${ARCH}, skipping"
		echo "To add support: $RCFILES/ssh/bin/update-clipboard-over-ssh"
		return 0
	fi

	# Install to ~/.local/bin -- the canonical location the binary's own
	# install-remote uses, and which is in PATH. Running the installer from
	# here makes install-remote's self-copy a no-op and pins install-local's
	# systemd ExecStart to this stable path (the old code copied to ~/bin, a
	# different location than where the shims land, leaving a redundant binary).
	mkdir -p ~/.local/bin
	cp "$CACHED_BIN" ~/.local/bin/clipboard-over-ssh
	chmod 755 ~/.local/bin/clipboard-over-ssh

	# Purge stale shims/binary from the superseded ssh-clipboard-bridge era:
	# ~/bin precedes ~/.local/bin in PATH, so a leftover ~/bin/xclip would
	# shadow the real ~/.local/bin shim (it is now a dangling symlink to a
	# repo file that no longer exists).
	rm -f ~/bin/clipboard-over-ssh ~/bin/xclip ~/bin/wl-paste

	if [ $SERVER -eq 1 ]; then
		# Remote/server: install xclip/wl-paste shims into ~/.local/bin.
		~/.local/bin/clipboard-over-ssh install-remote
	else
		# Desktop/local: install the systemd socket-activated server.
		~/.local/bin/clipboard-over-ssh install-local
	fi
}

function kitty_conf {
	# bash/include/kitty aliases ssh to `kitten ssh` inside kitty, and by
	# default the ssh kitten injects its own -o ControlPath/ControlMaster
	# options on the ssh command line, which override ~/.ssh/config and move
	# mux masters out of ~/.ssh/tmp/. kitty/ssh.conf disables that
	# (share_connections no) so the ssh() ControlPath policy stays in charge.
	mkdir -p ~/.config/kitty
	ln -sf "$RCFILES/kitty/ssh.conf" ~/.config/kitty/ssh.conf
	# The select_word kitten: double click without the trailing period.
	# kitty.conf is not managed here; the mouse_map lines that turn it on
	# are in the kitten's docstring.
	ln -sf "$RCFILES/kitty/select_word.py" ~/.config/kitty/select_word.py
}

function claude {
	DOT_CLAUDE_DIR=~/github/mithro/dot-claude

	# Clone dot-claude repository if it doesn't exist
	if [ ! -d "$DOT_CLAUDE_DIR" ]; then
		echo "Cloning dot-claude repository..."
		mkdir -p ~/github/mithro
		git clone git@github.com:mithro/dot-claude.git "$DOT_CLAUDE_DIR"
	fi

	# ~/.claude is a real directory that Claude Code fills with its own
	# state. dot-claude's install.py links the few configuration files into
	# it (settings.json, CLAUDE.md, the status line script) and never
	# overwrites one that differs. Where ~/.claude is still the old symlink
	# to the whole checkout it migrates, but refuses while claude is running;
	# then exit every session and run it again from a plain shell.
	if [ -x "$DOT_CLAUDE_DIR/install.py" ]; then
		"$DOT_CLAUDE_DIR/install.py" --apply || echo "Warning: dot-claude install.py did not finish; see its output above" >&2
	else
		echo "Warning: $DOT_CLAUDE_DIR/install.py missing; update the dot-claude checkout" >&2
	fi

	# claude-notify-gnome provides the desktop notification hook referenced
	# by dot-claude's settings.json. Clone it so the hooks resolve, and (on
	# desktops) install its GNOME focus systemd user service.
	NOTIFY_DIR=~/github/mithro/claude-notify-gnome
	if [ ! -d "$NOTIFY_DIR" ]; then
		echo "Cloning claude-notify-gnome repository..."
		mkdir -p ~/github/mithro
		git clone git@github.com:mithro/claude-notify-gnome.git "$NOTIFY_DIR"
	fi
	if [ $SERVER -ne 1 ] && [ -x "$NOTIFY_DIR/install_service.sh" ]; then
		( cd "$NOTIFY_DIR" && ./install_service.sh ) || echo "Warning: claude-notify-gnome focus service not installed"
	fi

	# Machine-wide managed settings (cleanupPeriodDays, no background
	# auto-update), which every claude process loads, in every profile and
	# including Agent SDK ones run without user settings. Why:
	# dot-claude/etc-claude-code/README.md. An installed file that is an
	# earlier version of ours is replaced; one changed by hand never is.
	"$RCFILES/bin/claude-managed-settings.py" "$DOT_CLAUDE_DIR" || echo "Warning: managed settings not installed; see above" >&2

	# Plugins never update themselves; a stale one is how transcripts were
	# lost in 2026. Refresh all marketplaces and update every user plugin.
	"$RCFILES/bin/claude-plugins-update.py" || echo "Warning: some Claude plugins did not update"
}

function claude_profile {
	# Hosts with Claude Code. claude-profile
	# (https://github.com/mithro/go-claude-profile) launches Claude Code in a
	# per-account profile (~/.claude-NAME), inside a resource-limited systemd
	# scope, with its temp files on disk. This step installs the package, the
	# per-user units, and makes a plain `claude` run it.
	if ! "$RCFILES/bin/claude-cli" --where > /dev/null; then
		echo "claude_profile: Claude Code not installed, skipping" >&2
		return 0
	fi

	# Hosts whose apt sources are ansible-managed already carry the repo
	# (through the apt proxy); a second source beside it fails the
	# apt_sources role's proxy-bypass assert (same guard as tmux_saver). A
	# .list from an earlier hand install is left alone too.
	if ! grep -qs 'go-claude-profile' /etc/apt/sources.list.d/*.sources /etc/apt/sources.list.d/*.list; then
		# Each suite is a separate flat repository. The binaries are static
		# Go, so trixie is used on every machine (as for claude_teleport).
		local suite=trixie
		local base=https://apt-proxy.welland.mithis.com/go-claude-profile
		if ! curl -fsSL --max-time 6 -o /dev/null "$base/$suite/InRelease"; then
			base=https://mith.ro/go-claude-profile
		fi
		if ! curl -fsSL --max-time 15 -o /dev/null "$base/$suite/InRelease"; then
			echo "claude_profile: repo unreachable at $base/$suite, skipping" >&2
			return 0
		fi
		echo "Adding go-claude-profile apt repo from $base/$suite ..."
		sudo install -d -m0755 /etc/apt/keyrings
		curl -fsSL "$base/go-claude-profile.gpg" \
			| sudo tee /etc/apt/keyrings/go-claude-profile.gpg > /dev/null
		sudo chmod 0644 /etc/apt/keyrings/go-claude-profile.gpg
		printf 'Types: deb\nURIs: %s/%s/\nSuites: ./\nSigned-By: /etc/apt/keyrings/go-claude-profile.gpg\n' "$base" "$suite" \
			| sudo tee /etc/apt/sources.list.d/go-claude-profile.sources > /dev/null
	fi
	# Non-fatal, like tmux_saver: a failed update must not stop the rest.
	apt_get update || true
	if ! apt_get install claude-profile; then
		echo "claude_profile: install failed, skipping setup" >&2
		return 0
	fi

	# The shared part of config.json: the accounts and the work-type configs
	# (code, infra, docs, minimal; wafer-space, fpgas-online). Keeps what the host and claude-profile
	# wrote there. The configs link each profile's rules to ~/.claude/rules
	# (a host's own instructions), which therefore has to exist.
	mkdir -p ~/.claude/rules
	"$RCFILES/bin/claude-profile-config.py" --apply ||
		echo "claude_profile: config.json not updated; see the message above" >&2

	# Per-user files: slice units, the temp directory's cleanup rule. Run
	# again on every setup, as the README says to after adding a profile.
	XDG_RUNTIME_DIR="/run/user/$(id -u)" claude-profile setup install ||
		echo "claude_profile: setup install failed; see claude-profile doctor" >&2

	# Make a plain `claude` run claude-profile: a symlink in a directory of
	# its own, which bash/include/path puts first on PATH. Not ~/bin: Debian's
	# ~/.profile puts ~/.local/bin (Claude Code's own `claude`) ahead of it.
	# ~/.local/bin/claude is left alone; the installer and updater rewrite it.
	mkdir -p ~/.local/claude-profile/bin
	ln -sfn /usr/bin/claude-profile ~/.local/claude-profile/bin/claude
}

function claude_teleport {
	# Move an in-progress Claude Code session between machines
	# (https://github.com/mithro/go-claude-teleport). Installed from the
	# project's own apt repository so it updates with the rest of the system.
	echo "Installing claude-teleport..."

	# Add the go-claude-teleport apt repository. It is a flat, per-suite repo
	# of a single static binary; that binary is suite-independent, so the
	# trixie suite is used on every machine (Debian and Ubuntu alike).
	#
	# Hosts that already carry the repo as an ansible-rendered .sources
	# (through the apt proxy) must not get a direct mith.ro .list beside it:
	# that fails the apt_sources role's proxy-bypass assert (same guard as
	# tmux_saver below). A .list from an earlier hand install counts too: a
	# second source for the same URL with another keyring path makes apt
	# refuse every source ("Conflicting values set for option Signed-By"),
	# as it did on desktop.buddy on 2026-12-24. Commented-out lines do not
	# count (a release upgrade comments out third-party sources), and nor
	# does this step's own file, which it rewrites with a fresh key.
	if ! grep -lsE '^[^#]*go-claude-teleport' /etc/apt/sources.list.d/*.sources /etc/apt/sources.list.d/*.list |
		grep -qv '^/etc/apt/sources.list.d/go-claude-teleport.list$'; then
		sudo install -d -m0755 /etc/apt/keyrings
		curl -fsSL https://mith.ro/go-claude-teleport/go-claude-teleport.gpg \
			| sudo tee /etc/apt/keyrings/go-claude-teleport.gpg > /dev/null
		sudo chmod go+r /etc/apt/keyrings/go-claude-teleport.gpg
		echo "deb [signed-by=/etc/apt/keyrings/go-claude-teleport.gpg] https://mith.ro/go-claude-teleport/trixie/ ./" \
			| sudo tee /etc/apt/sources.list.d/go-claude-teleport.list > /dev/null
	fi

	# Update and install (apt-get install upgrades to the newest published).
	apt_get update
	apt_get install claude-teleport
}

PLAYWRIGHT_MCP_VERSION=0.0.82

function playwright_mcp {
	# Hosts with Claude Code. ONE shared, sandboxed Playwright MCP server per
	# host (systemd/user/playwright-mcp.*) instead of the official plugin's
	# per-session `npx @playwright/mcp@latest` (13 idle copies seen on ten64,
	# 2026-09-27). Socket-activated on 127.0.0.1:26271; see the unit comments.
	# NB: this script defines a `claude` FUNCTION (the dot-claude step), and
	# the first `claude` on PATH may be claude-profile's launcher, so the CLI
	# is found and run through bin/claude-cli (see claude_in below).
	if ! "$RCFILES/bin/claude-cli" --where > /dev/null || ! command -v npm > /dev/null; then
		echo "playwright_mcp: claude or npm not installed, skipping" >&2
		return 0
	fi

	local prefix=~/.local/share/playwright-mcp
	local cache=~/.cache/playwright-mcp

	# Pinned server + the Chromium build that exact Playwright expects, in a
	# private browser dir (the unit's sandbox can only write under $cache).
	npm install --prefix "$prefix" --save-exact "@playwright/mcp@$PLAYWRIGHT_MCP_VERSION"
	PLAYWRIGHT_BROWSERS_PATH="$cache/browsers" \
		"$prefix/node_modules/.bin/playwright" install --only-shell chromium
	# ReadWritePaths= fails the unit if a (non-optional) path is missing.
	mkdir -p "$cache/output" "$cache/browsers" "$cache/xdg-cache" "$cache/xdg-config"

	# The version is part of the fingerprint: a running server keeps the old
	# version until it is bounced (which ends its open browser sessions).
	mcp_socket_units playwright-mcp "$PLAYWRIGHT_MCP_VERSION"

	# Point Claude Code at the shared server, and turn off the per-session
	# plugin it replaces (harmless if that plugin was never installed).
	claude_mcp_http playwright http://127.0.0.1:26271/mcp
	claude_plugin_disable playwright@claude-plugins-official
}

function playwright_stealth_mcp {
	# Hosts with google-chrome AND a remote display to show it on (Chrome
	# Remote Desktop :20 and/or TigerVNC :99) -- in practice desktop. A shared
	# HEADED Playwright MCP server driving the real google-chrome, replacing a
	# per-session stdio `playwright-stealth` server. Socket-activated on
	# 127.0.0.1:26272; see systemd/user/playwright-stealth-mcp.service.
	# Reuses playwright_mcp()'s pinned install, so must run after it.
	if [ ! -x /usr/bin/google-chrome ] ||
		{ [ ! -x /opt/google/chrome-remote-desktop/chrome-remote-desktop ] &&
			! command -v Xtigervnc > /dev/null; }; then
		echo "playwright_stealth_mcp: no google-chrome + CRD/TigerVNC, skipping" >&2
		return 0
	fi
	if [ ! -x ~/.local/share/playwright-mcp/node_modules/.bin/playwright-mcp ] ||
		! "$RCFILES/bin/claude-cli" --where > /dev/null; then
		echo "playwright_stealth_mcp: playwright_mcp not installed, skipping" >&2
		return 0
	fi

	local cache=~/.cache/playwright-stealth-mcp
	local state=~/.config/playwright-mcp/stealth-storage-state.json
	# ReadWritePaths= fails the unit if a (non-optional) path is missing.
	mkdir -p "$cache/output" "$cache/xdg-cache" "$cache/xdg-config" ~/.config/playwright-mcp
	# --storage-state must exist. Start empty; it holds live cookies once
	# filled by ~/bin/playwright-mcp-export-storage-state.js, so keep it 0600.
	if [ ! -f "$state" ]; then
		(umask 077 && echo '{"cookies": [], "origins": []}' > "$state")
	fi

	mcp_socket_units playwright-stealth-mcp "$PLAYWRIGHT_MCP_VERSION"
	claude_mcp_http playwright-stealth http://127.0.0.1:26272/mcp
}

function ngsw_mcp {
	# Hosts with python3-netgear-switch-library (ten64). Shared, socket-activated
	# netgear switch MCP server on 127.0.0.1:26273 (systemd/user/ngsw-mcp.*),
	# used by dot-claude's netgear-switch plugin (which carries the URL). Needs
	# ~/.config/ngsw/inventory.toml + get-cred.sh, which hold site config and
	# are not in this (public) repo.
	if [ ! -x /usr/bin/ngsw-mcp ]; then
		echo "ngsw_mcp: ngsw-mcp not installed, skipping" >&2
		return 0
	fi
	mcp_socket_units ngsw-mcp
}

function mcp_socket_units {
	# mcp_socket_units NAME [EXTRA]: install one socket-activated MCP stack --
	# NAME.socket -> NAME-proxy.service -> NAME.service -- and enable the
	# socket. When the units (or EXTRA, e.g. a pinned server version) differ
	# from the last install, restart the socket and stop the proxy + server so
	# everything comes back on the new config: a running .socket keeps its old
	# ListenStream=, and a running server its old ExecStart=, until bounced
	# (seen moving the ports, 2026-10-01). Claude Code clients get a 404 for
	# their lost MCP session and transparently re-initialize (verified
	# 2026-10-01); a stealth/playwright browser's open tabs are lost. Helper
	# scripts the units run (~/bin/wait-listen.py, ~/bin/playwright-mcp-*) are
	# not fingerprinted: they are read afresh at every server start anyway.
	# The first run on a host (no stamp yet) always bounces.
	local name=$1 extra=${2:-}
	local units=("$name.socket" "$name-proxy.service" "$name.service")
	local stamp=~/.local/state/rcfiles/$name.fingerprint
	local unit fingerprint
	mkdir -p ~/.config/systemd/user ~/.local/state/rcfiles
	for unit in "${units[@]}"; do
		ln -sf "$RCFILES/systemd/user/$unit" ~/.config/systemd/user/"$unit"
	done
	fingerprint=$(cd "$RCFILES/systemd/user" && { cat "${units[@]}" && echo "$extra"; } | sha256sum)
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user daemon-reload || true
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user enable --now "$name.socket" || true
	if [ ! -f "$stamp" ] || [ "$(cat "$stamp")" != "$fingerprint" ]; then
		XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user stop \
			"$name-proxy.service" "$name.service" || true
		XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user reset-failed "$name.socket" || true
		# Only record the new fingerprint once the bounce worked, so a
		# transient failure (e.g. port briefly busy) is retried next run.
		if ! XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user restart "$name.socket"; then
			echo "mcp_socket_units: restarting $name.socket failed; will retry next run" >&2
			return 0
		fi
	fi
	echo "$fingerprint" > "$stamp"
}

function claude_config_dirs {
	# Every Claude Code config directory on this host, one per line: "" for
	# the default (~/.claude, whose user-scope MCP servers live in
	# ~/.claude.json), then each claude-profile profile (~/.claude-NAME, run
	# with CLAUDE_CONFIG_DIR, its MCP servers in ~/.claude-NAME/.claude.json).
	# User-scope MCP servers and plugin switches are per directory, so a
	# change made only in the default never reaches sessions in a profile
	# (seen on x1c-work, 2026-12-07: 38 of 41 sessions were in a profile).
	local dir
	echo ""
	for dir in ~/.claude-*/; do
		dir=${dir%/}
		# A profile is a directory Claude Code has written its .claude.json
		# into; skip anything else (and links, which share another's files).
		if [ ! -L "$dir" ] && [ -f "$dir/.claude.json" ] && [ ! -L "$dir/.claude.json" ]; then
			echo "$dir"
		fi
	done
}

function claude_mcp_http {
	# claude_mcp_http NAME URL: register a user-scope HTTP MCP server with
	# Claude Code, or re-point an existing NAME (of any transport) at URL, in
	# every config directory (claude_config_dirs). A bare
	# `claude mcp get || add` would leave old URLs behind forever.
	# Never fails: .claude.json is rewritten constantly by running sessions,
	# and a torn read must not abort the rest of setup.sh (set -e).
	local name=$1 url=$2 dir
	while IFS= read -r dir; do
		claude_mcp_http_in "$dir" "$name" "$url"
	done < <(claude_config_dirs)
}

function claude_mcp_http_in {
	# claude_mcp_http_in DIR NAME URL: claude_mcp_http for one config
	# directory ("" is the default).
	local dir=$1 name=$2 url=$3 entry="" json label
	if [ -n "$dir" ]; then
		json=$dir/.claude.json
		label=$dir
	else
		json=~/.claude.json
		label="default profile"
	fi
	if [ -f "$json" ]; then
		if ! entry=$(jq -r --arg n "$name" \
			'.mcpServers[$n] // empty | "\(.type // "")\t\(.url // "")"' "$json"); then
			echo "claude_mcp_http: cannot read $json; $name not checked" >&2
			return 0
		fi
	fi
	if [ "$entry" = $'http\t'"$url" ]; then
		return 0
	fi
	if [ -n "$entry" ]; then
		claude_in "$dir" mcp remove --scope user "$name" ||
			echo "claude_mcp_http: removing old $name ($label) failed" >&2
	fi
	claude_in "$dir" mcp add --scope user --transport http "$name" "$url" ||
		echo "claude_mcp_http: adding $name -> $url ($label) failed" >&2
}

function claude_plugin_disable {
	# claude_plugin_disable PLUGIN: switch PLUGIN off in every config
	# directory (claude_config_dirs) where it is installed and still on.
	# Looking first keeps "already disabled" and "not found" out of the log
	# for every profile on every run.
	local plugin=$1 dir list enabled
	while IFS= read -r dir; do
		# Two steps, not a pipe: without pipefail a pipe's status is jq's,
		# which succeeds on the empty output of a `plugin list` that failed.
		if ! list=$(claude_in "$dir" plugin list --json) ||
			! enabled=$(jq -r --arg p "$plugin" \
				'.[] | select(.id == $p and .scope == "user") | .enabled' <<< "$list"); then
			echo "claude_plugin_disable: cannot list plugins in ${dir:-~/.claude}; $plugin not checked" >&2
			continue
		fi
		if [ "$enabled" = true ]; then
			claude_in "$dir" plugin disable "$plugin" > /dev/null ||
				echo "claude_plugin_disable: disabling $plugin in ${dir:-~/.claude} failed" >&2
		fi
	done < <(claude_config_dirs)
}

function claude_in {
	# claude_in DIR ARGS...: run the Claude Code CLI (not this script's
	# `claude` function) against config directory DIR ("" is the default).
	local dir=$1
	shift
	#
	# bin/claude-cli, not `claude`: after claude_profile the first `claude` on
	# PATH is claude-profile's launcher, which ignores CLAUDE_CONFIG_DIR and
	# exits 2 where it cannot ask for a profile.
	if [ -n "$dir" ]; then
		CLAUDE_CONFIG_DIR=$dir "$RCFILES/bin/claude-cli" "$@"
	else
		"$RCFILES/bin/claude-cli" "$@"
	fi
}

function tmux_persistence {
	# All hosts. Run the tmux server (and the ssh-agent it fronts) as lingering
	# systemd --user units so they survive any login/logout, SSH disconnect, or
	# Wayland/compositor crash — instead of as children of the terminal/SSH
	# session that launched them. (A session-scoped tmux server is killed when
	# that login session's scope is torn down on logout, regardless of linger.)
	# See docs/plans/2026-06-03-tmux-ssh-agent-persistence.md

	# Window 0 of the default tmux session tails this. linkit skips it (the
	# hyphen in the name collides with the host-variant convention), so link it
	# explicitly here.
	ln -sf "$RCFILES/tmux/tmux-help" ~/.tmux-help

	# tmux-server.service pins SSH_AUTH_SOCK at a stable per-host "front" socket, so every
	# pane inherits the right agent regardless of bash/zsh login shell. The unit is
	# identical on every host; only this symlink's target is host-specific, keyed
	# on the SAME mux-or-not condition that gates ssh_agent_mux:
	#   - servers (ssh-agent-mux present): front -> mux.sock   (local + forwarded)
	#   - laptops/desktops (no mux):       front -> local.sock (local agent only)
	mkdir -p ~/.ssh/agent
	if [ $SERVER -eq 1 ]; then
		ln -sf mux.sock ~/.ssh/agent/front.sock
	else
		ln -sf local.sock ~/.ssh/agent/front.sock
	fi

	mkdir -p ~/.config/systemd/user
	ln -sf "$RCFILES/systemd/user/tmux-server.service" ~/.config/systemd/user/tmux-server.service
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user daemon-reload || true

	# Ubuntu's stock ssh-agent.socket (openssh_agent) is redundant and would set a
	# competing SSH_AUTH_SOCK; mask it so our agent stack (local agent, plus the
	# mux on servers) is the only ssh-agent. It is enabled at global scope, so mask
	# (not just disable) is required to keep it from starting at boot.
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user mask ssh-agent.socket || true

	# Make front.sock the SINGLE session-wide ssh-agent: point SSH_AUTH_SOCK at it
	# for the whole user session (GUI / kitty / bare shells), matching tmux-server.service
	# (front.sock -> mux.sock on servers, -> local.sock on laptops, per above — so
	# the only server/laptop difference stays "is the mux running"). And mask gcr's
	# ssh-agent so nothing competes / hijacks SSH_AUTH_SOCK via its ExecStartPost
	# set-environment. gnome-keyring secrets/pkcs11 (a separate daemon) are
	# untouched. Keys are added manually (ssh-add) into the local agent; gcr's GUI
	# auto-unlock no longer applies.
	mkdir -p ~/.config/environment.d
	ln -sf "$RCFILES/systemd/environment.d/10-ssh-agent.conf" \
		~/.config/environment.d/10-ssh-agent.conf
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user mask \
		gcr-ssh-agent.socket gcr-ssh-agent.service || true

	# Enable tmux-server.service but do NOT start it now: an existing tmux server
	# may hold the default socket. It activates cleanly at the next boot/login.
	# NB: named tmux-server (NOT tmux.service) to avoid tmux-continuum's
	# @continuum-boot feature, which hardcodes a unit named "tmux.service" and
	# (with boot off, our default) runs `systemctl --user disable tmux.service`
	# on every plugin load — which would otherwise keep disabling this unit.
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user enable tmux-server.service || true
}

function tmux_saver {
	# All hosts. go-tmux-saver (Go replacement for tmux-resurrect/continuum)
	# owns tmux session persistence: periodic saves via its user timer, restore
	# on server start via a tmux-server.service drop-in, prefix+M-s / M-r from
	# its setup-managed tmux.conf snippet (sourced by tmux/tmux.conf-postfix).
	# Installed from the signed apt repo at https://mith.ro/go-tmux-saver/ —
	# through the welland apt-cacher-ng proxy when reachable (cached, on-net),
	# else the public repo directly.
	#
	# MUST run after tmux_persistence: `setup install` writes a drop-in under
	# ~/.config/systemd/user/tmux-server.service.d/ and daemon-reloads.

	# Hosts whose apt sources are ansible-managed (the ten64s) already carry
	# the repo; don't fight the apt_sources role over the file.
	# A .list from a hand install counts too, a commented-out line does not
	# (see claude_teleport).
	if ! grep -qsE '^[^#]*go-tmux-saver' /etc/apt/sources.list.d/*.sources /etc/apt/sources.list.d/*.list; then
		# Each suite is a SEPARATE flat repository, so the suite is part of the
		# path -- the repo root has no Release file and apt 404s on it. The
		# package is a static Go binary depending only on tmux (>= 3.5), so the
		# trixie suite is used on every machine, Debian and Ubuntu alike (same
		# reasoning as claude_teleport above). Detecting the suite instead would
		# skip every Ubuntu host, which is not what this step is for.
		local suite=trixie
		local base=https://apt-proxy.welland.mithis.com/go-tmux-saver
		if ! curl -fsSL --max-time 6 -o /dev/null "$base/$suite/InRelease"; then
			base=https://mith.ro/go-tmux-saver
		fi
		if ! curl -fsSL --max-time 15 -o /dev/null "$base/$suite/InRelease"; then
			echo "tmux_saver: repo unreachable at $base/$suite, skipping install" >&2
			return 0
		fi
		echo "Adding go-tmux-saver apt repo from $base/$suite ..."
		sudo mkdir -p -m 755 /etc/apt/keyrings
		# go-tmux-saver.gpg is a binary keyring, installed under the
		# repository's name (docs/conventions.md in mithro/apt-repo-action).
		local key
		key="$(mktemp)"
		curl -fsSL -o "$key" "$base/go-tmux-saver.gpg"
		sudo install -m 0644 "$key" /etc/apt/keyrings/go-tmux-saver.gpg
		rm -f "$key"
		printf 'Types: deb\nURIs: %s/%s/\nSuites: ./\nSigned-By: /etc/apt/keyrings/go-tmux-saver.gpg\n' "$base" "$suite" \
			| sudo tee /etc/apt/sources.list.d/go-tmux-saver.sources > /dev/null
		# The keyring's name before the convention; nothing points at it now.
		sudo rm -f /etc/apt/keyrings/mithro-go-tmux-saver.gpg
		# Non-fatal: remove the source again rather than leave a broken one
		# wedging every later apt-get on the machine.
		if ! apt_get update; then
			echo "tmux_saver: apt-get update failed, skipping install" >&2
			sudo rm -f /etc/apt/sources.list.d/go-tmux-saver.sources
			apt_get update || true
			return 0
		fi
	fi
	if ! apt_get install go-tmux-saver; then
		echo "tmux_saver: install failed, skipping setup" >&2
		return 0
	fi

	# First run: create config.json + units + tmux.conf snippet, enable timers.
	# Later runs: re-render and apply any drift (exit 1 = "drift was fixed",
	# not an error). An existing config.json is never overwritten.
	if [ -e ~/.config/go-tmux-saver/config.json ]; then
		go-tmux-saver setup update || true
	else
		go-tmux-saver setup install
	fi
}

# The oldest claude-profile whose `remote watchdog` and `remote refresh` the
# Remote Control timers may run; also in the two units' ExecCondition.
CLAUDE_PROFILE_REMOTE_MIN=0.0.post777

function claude_remote_control {
	# The always-on hosts: Claude Code Remote Control as a lingering user
	# service in the claude-profile profile `rc` (account me@mith.ro), with a
	# watchdog and an hourly refresh. What each unit does is in
	# systemd/user/claude-remote-control@.service.
	#
	# Every host gets the unit files linked. A host is switched on by logging
	# the profile in, which needs a person and a browser, once:
	#   1. claude-profile new rc
	#      (the login, for me@mith.ro: the config `rc` names the account)
	#   2. ./setup.sh claude_profile claude_remote_control
	#      (claude_profile first: it writes the config `rc`, with the trust of
	#      ~/claude-rc, that the second step applies)
	# Step 2 (and every later run of this script) finds the login and enables
	# the service and its two timers; they start at boot (linger, ssh_agent
	# step). Nothing else is asked: the server has no terminal, so the two
	# questions Claude Code would put to a person are answered below, for
	# this profile only, whose whole purpose they are ("trust ~/claude-rc?",
	# through the config's trusted_folders, and "Enable Remote Control?").
	# NAME is the host's name, listed on claude.ai as "NAME remote control":
	# the name of an instance that is already enabled here, else the host's
	# name without .mithis.com (ten64.welland). To switch a host off again:
	#   systemctl --user disable --now claude-remote-control@NAME.service \
	#     claude-remote-control-watchdog@NAME.timer \
	#     claude-remote-control-refresh@NAME.timer
	#
	# A host set up before December 2026 runs the server in the profile
	# `remote` (~/.claude-remote, ~/claude-remote). The unit no longer starts
	# there, so such a host is moved by hand, keeping its login (this stops
	# the server and every session and job started from it):
	#   systemctl --user stop claude-remote-control@NAME.service
	#   mv ~/.claude-remote ~/.claude-rc && mv ~/claude-remote ~/claude-rc
	#   in ~/.claude-rc/plugins/known_marketplaces.json and
	#     installed_plugins.json, replace /home/USER/.claude-remote/ with
	#     /home/USER/.claude-rc/ (else no plugin loads, the hooks included)
	#   in ~/.config/claude-profile/config.json, rename profiles.remote to
	#     profiles.rc
	#   ./setup.sh claude_profile   (writes the config `rc` into config.json)
	#   claude-profile apply --config rc rc && claude-profile setup install
	#   ./setup.sh claude_remote_control
	local unit_dir=~/.config/systemd/user unit name=""
	mkdir -p "$unit_dir"
	for unit in claude-remote-control@.service \
		claude-remote-control-watchdog@.service claude-remote-control-watchdog@.timer \
		claude-remote-control-refresh@.service claude-remote-control-refresh@.timer; do
		ln -sf "$RCFILES/systemd/user/$unit" "$unit_dir/$unit"
	done
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user daemon-reload || true

	if [ ! -f ~/.claude-rc/.credentials.json ]; then
		echo "claude_remote_control: profile rc is not logged in here; units linked, nothing enabled (steps: see setup.sh)" >&2
		if [ -f ~/.claude-remote/.credentials.json ]; then
			echo "claude_remote_control: WARNING: this host still has the old profile 'remote'." >&2
			echo "claude_remote_control: WARNING: a server that is running keeps running, unwatched, and will NOT start again (not after a reboot either) until the profile is moved to 'rc': see the steps in setup.sh's claude_remote_control." >&2
		fi
		return 0
	fi
	# Keep the name an instance already runs under: a new name would list the
	# host twice on claude.ai.
	for unit in "$unit_dir"/default.target.wants/claude-remote-control@*.service; do
		if [ -L "$unit" ]; then
			name=${unit##*/claude-remote-control@}
			name=${name%.service}
			break
		fi
	done
	if [ -z "$name" ]; then
		name=$(hostname -f || hostname)
		name=${name%.mithis.com}
	fi
	# The server's working directory, trusted by the config `rc`: apply
	# records that in the profile (as the hourly refresh does).
	mkdir -p ~/claude-rc
	claude-profile apply rc ||
		echo "claude_remote_control: claude-profile apply rc failed; the server will not start while ~/claude-rc is not trusted" >&2
	# "Enable Remote Control?" is asked once per profile, and without the
	# answer the server only waits for one. Claude Code (2.1.346) keeps it as
	# remoteDialogSeen in the profile's .claude.json and has no command for
	# it. Written only while it is missing, which is before the server's
	# first start, so nothing else is writing the file.
	local global=~/.claude-rc/.claude.json
	if [ -f "$global" ] && [ "$(jq -r '.remoteDialogSeen // false' "$global")" != true ]; then
		if (umask 077 && jq '.remoteDialogSeen = true' "$global" > "$global.rcfiles-new"); then
			mv "$global.rcfiles-new" "$global"
		else
			echo "claude_remote_control: could not record the Remote Control answer in $global" >&2
		fi
	fi
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user enable --now "claude-remote-control@$name.service" \
		"claude-remote-control-watchdog@$name.timer" \
		"claude-remote-control-refresh@$name.timer" ||
		echo "claude_remote_control: enabling the units for $name failed; see systemctl --user status" >&2
	# The two timers' services skip themselves, silently, where claude-profile
	# is missing or older than CLAUDE_PROFILE_REMOTE_MIN (ExecCondition in the
	# units, which carry the same number and the reason for it): say so here.
	local have=""
	if [ -x /usr/bin/claude-profile ]; then
		have=$(/usr/bin/claude-profile version | cut -d" " -f2)
	fi
	if ! dpkg --compare-versions "$have" ge "$CLAUDE_PROFILE_REMOTE_MIN"; then
		echo "claude_remote_control: WARNING: claude-profile is ${have:-not installed} and the watchdog and refresh need $CLAUDE_PROFILE_REMOTE_MIN or newer; they do nothing until it is upgraded (./setup.sh claude_profile)" >&2
	fi
	# A server that is already running keeps the unit it was started from
	# until its next restart; it is not restarted here (that ends its
	# sessions). The refresh restarts it when it next needs to.
}
function claude_sessions_backup {
	# All hosts. Hourly, never-deleting mirror of Claude Code session storage
	# (~/.claude and every ~/.claude-* profile: projects, history.jsonl, todos,
	# tasks, sessions, file-history, jobs; plus the episodic-memory archive and
	# Claude Desktop state) to
	# big-storage:/backups/machines/<machine>/claude-sessions/. Exists because
	# Claude Code's cleanupPeriodDays sweep deleted months of transcripts on
	# 2026-09-12 (see bin/claude-sessions-backup.py for the design).
	#
	# Two host-specific pieces are NOT done here and must be set up once by
	# hand on a new machine (they involve key material):
	#   1. ssh-keygen -t ed25519 -N "" -f ~/.ssh/keys/claude-sessions-backup
	#   2. add the .pub to ssh/authorized_keys.big-storage (format and reasons
	#      are in that file), re-run setup.sh on big-storage so it reaches
	#      ~/.ssh/authorized_keys, and mkdir -m700
	#      /backups/machines/<machine>/claude-sessions there.
	# big-storage itself copies locally and needs neither.
	#
	# bash/include/claude-sessions-backup prints a warning at shell start when
	# this machine (or, on big-storage, any machine) has gone 48h without a
	# full backup. A machine that is retired for good is silenced there with
	# touch /backups/machines/<machine>/claude-sessions/.retired
	mkdir -p ~/.config/systemd/user
	ln -sf "$RCFILES/systemd/user/claude-sessions-backup.service" \
		~/.config/systemd/user/claude-sessions-backup.service
	ln -sf "$RCFILES/systemd/user/claude-sessions-backup.timer" \
		~/.config/systemd/user/claude-sessions-backup.timer
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user daemon-reload || true
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user enable --now claude-sessions-backup.timer || true
}

function claude_update {
	# Hosts with Claude Code: hourly `claude update` as a user timer. It is the
	# only updater: the managed settings (installed by the claude step) switch
	# off the background one in every claude process. Why: the unit file and
	# dot-claude/etc-claude-code/README.md.
	mkdir -p ~/.config/systemd/user
	ln -sf "$RCFILES/systemd/user/claude-update.service" \
		~/.config/systemd/user/claude-update.service
	ln -sf "$RCFILES/systemd/user/claude-update.timer" \
		~/.config/systemd/user/claude-update.timer
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user daemon-reload || true
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user enable --now claude-update.timer || true
}

# Fix permissions
umask 022

function vim_python {
	# vim_python: print "X.Y SUFFIX" for the Python 3 that this host's Vim
	# embeds (SUFFIX as in ycm_core.cpython-314-x86_64-linux-gnu.so), or
	# nothing for a Vim without Python 3.
	local out
	mkdir -p "${XDG_CACHE_HOME:-$HOME/.cache}"
	out=$(mktemp -p "${XDG_CACHE_HOME:-$HOME/.cache}" vim-python.XXXXXX)
	# The path goes through the environment: any character may be in it.
	VIM_PYTHON_OUT="$out" vim -N -u NONE -i NONE -es \
		-c "py3 import os, sys, sysconfig; open(os.environ['VIM_PYTHON_OUT'], 'w').write('%d.%d %s' % (sys.version_info[0], sys.version_info[1], sysconfig.get_config_var('EXT_SUFFIX')))" \
		-c 'qa!' < /dev/null > /dev/null || true
	cat "$out"
	rm -f "$out"
}

function vim_ycm {
	# YouCompleteMe (vim/bundle/YouCompleteMe) has a compiled part, ycm_core,
	# which must be built for the Python that this host's Vim embeds, and
	# rebuilt when YouCompleteMe moves on. vim/vimrc leaves the plugin out
	# where it is not built, instead of having it complain at every start;
	# this step builds it where it is missing or older than YouCompleteMe
	# expects (the check YouCompleteMe makes itself: ycmd's CORE_VERSION).
	# The build takes minutes, and longer on the ten64s.
	local ycm="$RCFILES/vim/bundle/YouCompleteMe" py ext
	local ycmd="$ycm/third_party/ycmd"
	if [ ! -f "$ycm/install.py" ]; then
		echo "vim_ycm: $ycm is not checked out; run the submodules step" >&2
		return 0
	fi

	# A Vim without Python 3 (Debian's vim.basic) cannot run it at all.
	# vim-nox is the same terminal Vim with Python 3; the vim alternative
	# then points at it.
	if [ -z "$(vim_python)" ]; then
		apt_install_extra vim-nox
	fi
	read -r py ext < <(vim_python) || true
	if [ -z "$py" ]; then
		echo "vim_ycm: this Vim has no Python 3; YouCompleteMe stays off" >&2
		return 0
	fi

	# ycm_core.YcmCoreVersion() against ycmd's CORE_VERSION, as YouCompleteMe
	# itself checks before it starts ("YCM core library too old").
	if [ -f "$ycmd/ycm_core$ext" ] &&
		[ "$(cd "$ycmd" && "/usr/bin/python$py" -c 'import ycm_core; print(ycm_core.YcmCoreVersion())' 2>&1)" = "$(cat "$ycmd/CORE_VERSION")" ]; then
		return 0
	fi

	echo "Building YouCompleteMe for Python $py ..."
	apt_install_extra cmake build-essential "python$py-dev"
	local tool
	# python3.X-config comes with python3.X-dev, the headers the build needs.
	for tool in cmake g++ "/usr/bin/python$py" "python$py-config"; do
		if ! command -v "$tool" > /dev/null; then
			echo "vim_ycm: $tool is missing; YouCompleteMe stays off" >&2
			return 0
		fi
	done
	# The build's scratch files go to TMPDIR; keep them off /tmp (often RAM).
	local build="${XDG_CACHE_HOME:-$HOME/.cache}/rcfiles-ycm-build"
	mkdir -p "$build"
	# --clangd-completer also downloads clangd for C and C++ (YouCompleteMe
	# publishes it for x86_64 and aarch64). Python completion needs nothing
	# more than ycm_core.
	(cd "$ycm" && TMPDIR="$build" "/usr/bin/python$py" ./install.py --clangd-completer) ||
		echo "vim_ycm: building YouCompleteMe failed; see above. It stays off until it builds" >&2
	rm -rf "$build"
}

function awesome {
	# The awesome window manager and the GNOME panel session around it
	# (awesome/setup.sh). Run by name only, `./setup.sh awesome`: it installs
	# some sixty desktop packages, which a desktop needs only if it is to run
	# awesome.
	(cd "$RCFILES/awesome" && ./setup.sh)
}

# With arguments, run only the named steps (the function names below) and stop,
# e.g. after a change to one unit on a host where nothing else should be redone
# or restarted:
#   ./setup.sh claude_sessions_backup
# Without arguments everything below runs, as on a fresh install.
if [ $# -gt 0 ]; then
	for STEP in "$@"; do
		"$STEP"
	done
	exit 0
fi

submodules

bin

linkit ack
linkit bash
if [ ! -d ~/.shell_logs ]; then
	mkdir ~/.shell_logs
fi

linkit git
linkit other
linkit package
linkit tmux
linkit zsh
linkit vim

pkgs

tmux_plugins

bash_completions
ack
gh_install
uv_install
ssh_agent
ssh_agent_mux
clipboard_over_ssh
ssh
kitty_conf
claude
claude_profile
claude_teleport
playwright_mcp
playwright_stealth_mcp
ngsw_mcp
tmux_pkg
tmux_persistence
tmux_saver
claude_sessions_backup
claude_update
claude_remote_control
vim_ycm

# Run the Ubuntu version specific setup.
#(
#	. /etc/lsb-release
#	$DISTRIB_CODENAME
#)
