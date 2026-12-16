#!/bin/sh
# M52: the only command the aether-render key may run. In ych's authorized_keys:
#   from="<Mac>",command="/home/ych/aether-render/render-forced.sh",restrict ssh-ed25519 … aether-render
# It takes exactly "/srv/aether-world/world-render.sh KIND WxH" from SSH_ORIGINAL_COMMAND (the words the Mac
# sends) and runs this folder's world-render.sh with them; nothing else.
set -eu
set -- ${SSH_ORIGINAL_COMMAND:-}
[ "$#" -eq 3 ] && [ "$1" = /srv/aether-world/world-render.sh ] || { echo "refused" >&2; exit 2; }
case "$2" in mirror|eyes|monitor) ;; *) echo "refused" >&2; exit 2 ;; esac
case "$3" in *[!0-9x]*|x*|*x|*x*x*) echo "refused" >&2; exit 2 ;; *x*) ;; *) echo "refused" >&2; exit 2 ;; esac
exec /home/ych/aether-render/world-render.sh "$2" "$3"
