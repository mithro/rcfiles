# big-storage keeps its cyan status bar.
#
# linkit appends this part after tmux.conf-mithis.com, whose
# `status-bg blue` would otherwise win: tmux draws the bar with status-style
# and then lets status-bg / status-fg override it whenever they are not
# "default". So all three are set here.
set -g status-style bg=cyan,fg=black
set -g status-fg black
set -g status-bg cyan
