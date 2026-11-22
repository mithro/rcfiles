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
	# Symlink vendored completions into the XDG location bash-completion's
	# lazy loader (_completion_loader) checks first.
	# Yields gracefully if the system package later ships the same file.
	local DEST_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/bash-completion/completions"
	mkdir -p "$DEST_DIR"

	for FP in "$RCFILES"/bash/completion/*; do
		[ -f "$FP" ] || continue
		local NAME
		NAME=$(basename "$FP")

		# Skip helper scripts and docs — only command-named files are completions.
		case "$NAME" in
			update-*|README*|*.md) continue;;
		esac

		local DEST="$DEST_DIR/$NAME"
		local SYS="/usr/share/bash-completion/completions/$NAME"

		if [ -f "$SYS" ]; then
			echo "$SYS exists; removing local override $DEST"
			rm -f "$DEST"
			continue
		fi

		echo "$FP -> $DEST"
		ln -sf "$FP" "$DEST"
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
	sudo apt-get -y install \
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
	sudo apt-get -y install systemd-coredump || true

#		iprint \

	if [ $SERVER -ne 1 ]; then
		sudo apt-get -y install \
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
	# and clones plugins INSIDE this repo. Errors (e.g. no server
	# running) are expected and non-fatal.
	tmux source-file ~/.tmux.conf || true

	# Headless install of @plugin entries into ~/.tmux/plugins/.
	# Needs network; failure is non-fatal -- install later with prefix+I.
	"$TPM_INSTALL" \
		|| echo "Warning: tmux plugin install failed (no network?)" >&2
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
	sudo apt-get update
	sudo apt-get -y install gh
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
	if ! sudo apt-get update; then
		echo "tmux_pkg: apt-get update failed, keeping distro tmux" >&2
		sudo rm -f /etc/apt/sources.list.d/tmux.sources
		sudo apt-get update || true
		return 0
	fi
	sudo apt-get -y install tmux \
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
	curl -LsSf https://astral.sh/uv/install.sh | sh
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
}

function claude {
	DOT_CLAUDE_DIR=~/github/mithro/dot-claude

	# Clone dot-claude repository if it doesn't exist
	if [ ! -d "$DOT_CLAUDE_DIR" ]; then
		echo "Cloning dot-claude repository..."
		mkdir -p ~/github/mithro
		git clone git@github.com:mithro/dot-claude.git "$DOT_CLAUDE_DIR"
	fi

	# Create ~/.claude symlink if it doesn't exist
	if [ ! -e ~/.claude ]; then
		echo "Creating ~/.claude symlink to $DOT_CLAUDE_DIR"
		ln -s "$DOT_CLAUDE_DIR" ~/.claude
	elif [ ! -L ~/.claude ]; then
		echo "Warning: ~/.claude exists but is not a symlink"
		echo "Please manually fix this before continuing."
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

	# Machine-wide managed settings (cleanupPeriodDays), which every claude
	# process loads, including Agent SDK ones run without user settings. Why:
	# dot-claude/etc-claude-code/README.md. Never clobber a file that differs.
	MANAGED_SRC="$DOT_CLAUDE_DIR/etc-claude-code/managed-settings.json"
	MANAGED_DST=/etc/claude-code/managed-settings.json
	if [ -f "$MANAGED_SRC" ]; then
		if [ ! -e "$MANAGED_DST" ]; then
			echo "Installing $MANAGED_DST"
			sudo install -D -m 0644 "$MANAGED_SRC" "$MANAGED_DST"
		elif ! cmp -s "$MANAGED_SRC" "$MANAGED_DST"; then
			echo "Warning: $MANAGED_DST differs from $MANAGED_SRC; not overwriting:" >&2
			diff -u "$MANAGED_DST" "$MANAGED_SRC" >&2 || true
		fi
	fi

	# Plugins never update themselves; a stale one is how transcripts were
	# lost in 2026. Refresh all marketplaces and update every user plugin.
	"$RCFILES/bin/claude-plugins-update.py" || echo "Warning: some Claude plugins did not update"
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
	# tmux_saver below).
	if ! grep -qs 'go-claude-teleport' /etc/apt/sources.list.d/*.sources; then
		sudo install -d -m0755 /etc/apt/keyrings
		curl -fsSL https://mith.ro/go-claude-teleport/go-claude-teleport.gpg \
			| sudo tee /etc/apt/keyrings/go-claude-teleport.gpg > /dev/null
		sudo chmod go+r /etc/apt/keyrings/go-claude-teleport.gpg
		echo "deb [signed-by=/etc/apt/keyrings/go-claude-teleport.gpg] https://mith.ro/go-claude-teleport/trixie/ ./" \
			| sudo tee /etc/apt/sources.list.d/go-claude-teleport.list > /dev/null
	fi

	# Update and install (apt-get install upgrades to the newest published).
	sudo apt-get update
	sudo apt-get -y install claude-teleport
}

PLAYWRIGHT_MCP_VERSION=0.0.82

function playwright_mcp {
	# Hosts with Claude Code. ONE shared, sandboxed Playwright MCP server per
	# host (systemd/user/playwright-mcp.*) instead of the official plugin's
	# per-session `npx @playwright/mcp@latest` (13 idle copies seen on ten64,
	# 2026-09-27). Socket-activated on 127.0.0.1:8931; see the unit comments.
	# NB: this script defines a `claude` FUNCTION (the dot-claude step), which
	# shadows the CLI: `command -v claude` would find the function, so look on
	# PATH with `type -P`, and run the CLI below as `command claude`.
	if ! type -P claude > /dev/null || ! command -v npm > /dev/null; then
		echo "playwright_mcp: claude or npm not installed, skipping" >&2
		return 0
	fi

	local prefix=~/.local/share/playwright-mcp
	local cache=~/.cache/playwright-mcp
	local pkg="$prefix/node_modules/@playwright/mcp/package.json"
	local before=""
	if [ -f "$pkg" ]; then
		before=$(node -p "require('$pkg').version")
	fi

	# Pinned server + the Chromium build that exact Playwright expects, in a
	# private browser dir (the unit's sandbox can only write under $cache).
	npm install --prefix "$prefix" --save-exact "@playwright/mcp@$PLAYWRIGHT_MCP_VERSION"
	PLAYWRIGHT_BROWSERS_PATH="$cache/browsers" \
		"$prefix/node_modules/.bin/playwright" install --only-shell chromium
	# ReadWritePaths= fails the unit if a (non-optional) path is missing.
	mkdir -p "$cache/output" "$cache/browsers" "$cache/xdg-cache" "$cache/xdg-config"

	mkdir -p ~/.config/systemd/user
	local unit
	for unit in playwright-mcp.socket playwright-mcp-proxy.service playwright-mcp.service; do
		ln -sf "$RCFILES/systemd/user/$unit" ~/.config/systemd/user/$unit
	done
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user daemon-reload || true
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user enable --now playwright-mcp.socket || true
	# A running server keeps the old version until it idles out; only bounce it
	# when the version actually changed (this ends open browser sessions).
	if [ -n "$before" ] && [ "$before" != "$PLAYWRIGHT_MCP_VERSION" ]; then
		XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user stop \
			playwright-mcp-proxy.service playwright-mcp.service || true
	fi

	# Point Claude Code at the shared server, and turn off the per-session
	# plugin it replaces (harmless if that plugin was never installed).
	if ! command claude mcp get playwright > /dev/null; then
		command claude mcp add --scope user --transport http playwright http://127.0.0.1:8931/mcp
	fi
	command claude plugin disable playwright@claude-plugins-official || true
}

function ngsw_mcp {
	# Hosts with python3-netgear-switch-library (ten64). Shared, socket-activated
	# netgear switch MCP server on 127.0.0.1:8765 (systemd/user/ngsw-mcp.*),
	# used by dot-claude's netgear-switch plugin. Needs ~/.config/ngsw/
	# inventory.toml + get-cred.sh, which hold site config and are not in this
	# (public) repo.
	if [ ! -x /usr/bin/ngsw-mcp ]; then
		echo "ngsw_mcp: ngsw-mcp not installed, skipping" >&2
		return 0
	fi
	mkdir -p ~/.config/systemd/user
	local unit
	for unit in ngsw-mcp.socket ngsw-mcp-proxy.service ngsw-mcp.service; do
		ln -sf "$RCFILES/systemd/user/$unit" ~/.config/systemd/user/$unit
	done
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user daemon-reload || true
	XDG_RUNTIME_DIR="/run/user/$(id -u)" systemctl --user enable --now ngsw-mcp.socket || true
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
	if ! grep -qs 'go-tmux-saver' /etc/apt/sources.list.d/*.sources; then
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
		if ! sudo apt-get update; then
			echo "tmux_saver: apt-get update failed, skipping install" >&2
			sudo rm -f /etc/apt/sources.list.d/go-tmux-saver.sources
			sudo apt-get update || true
			return 0
		fi
	fi
	if ! sudo apt-get -y install go-tmux-saver; then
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

# Fix permissions
umask 022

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
claude_teleport
playwright_mcp
ngsw_mcp
tmux_pkg
tmux_persistence
tmux_saver
claude_sessions_backup

if [ $SERVER -ne 1 ]; then
	(
		cd awesome
		./setup.sh
	)
fi

# Run the Ubuntu version specific setup.
#(
#	. /etc/lsb-release
#	$DISTRIB_CODENAME
#)
