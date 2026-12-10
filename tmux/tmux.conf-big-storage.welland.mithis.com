# big-storage keeps the light blue (cyan) it always had, so it can be told
# apart from desktop.buddy, which gets the generic mithis.com blue.
# Concatenated after tmux.conf-mithis.com by setup.sh's linkit(), so these win.
set -g status-fg black
set -g status-bg cyan
