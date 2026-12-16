#!/bin/sh
# M52: her picture, or the user's monitor, drawn on the G16's Intel Arc iGPU (see docs/m52.md).
#   world-render.sh mirror|eyes|monitor WIDTHxHEIGHT  < frame.json  > picture.png
# The frame (the world's state, as aether/world/mirror.py writes it) comes on stdin, the PNG goes to stdout.
# mirror and eyes are hers; monitor (12-16) is the user's fixed camera, for the dashboard only, drawn as a
# one-frame film. Only Intel's Vulkan driver is offered to Godot (VK_ICD_FILENAMES), and GLX is Mesa's, so the
# NVIDIA card that serves the 9B is never opened. The display is a virtual one (xvfb-run), torn down with the
# render. Installed as ~ych/aether-render/world-render.sh, run only through render-forced.sh.
set -eu
kind=${1:-}
size=${2:-768x768}
case "$kind" in mirror|eyes|monitor) ;; *) echo "kind: mirror, eyes or monitor" >&2; exit 2 ;; esac
case "$size" in *[!0-9x]*|x*|*x) echo "size: WIDTHxHEIGHT" >&2; exit 2 ;; esac
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
head -c 2000000 > "$tmp/frame.json"
if [ "$kind" = monitor ]; then
    mkdir "$tmp/film"
    set -- --film "$tmp/frame.json" --out "$tmp/film"
    picture="$tmp/film/frame-00000.png"
else
    set -- "--$kind-shot" "$tmp/frame.json" --out "$tmp/out.png"
    picture="$tmp/out.png"
fi
if ! VK_ICD_FILENAMES=/usr/share/vulkan/icd.d/intel_icd.json __GLX_VENDOR_LIBRARY_NAME=mesa \
        timeout 60 nice -n 5 xvfb-run -a -s "-screen 0 ${size}x24" \
        /srv/aether-world/godot/Godot_v4.8-stable_linux.x86_64 --path /srv/aether-world/render/spectator \
        --rendering-driver vulkan --resolution "$size" -- "$@" > "$tmp/log" 2>&1; then
    tail -n 20 "$tmp/log" >&2
    exit 1
fi
grep -q "Intel" "$tmp/log" || { echo "not drawn on the Intel GPU:" >&2; grep -i "vulkan\|opengl" "$tmp/log" >&2; exit 1; }
[ -s "$picture" ] || { echo "no picture" >&2; tail -n 20 "$tmp/log" >&2; exit 1; }
cat "$picture"
