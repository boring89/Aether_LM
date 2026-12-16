#!/bin/sh
# M52: her picture, drawn on the G16's Intel Arc iGPU (not set up yet; see docs/m52.md).
#   world-render.sh mirror|eyes WIDTHxHEIGHT  < frame.json  > picture.png
# The frame (the world's state, as aether/world/mirror.py writes it) comes on stdin, the PNG goes to stdout.
# Only Intel's Vulkan driver is offered to Godot (VK_ICD_FILENAMES), and GLX is Mesa's, so the NVIDIA card that
# serves the 9B is never opened. The display is a virtual one (xvfb-run), torn down with the render.
set -eu
kind=${1:-}
size=${2:-768x768}
case "$kind" in mirror|eyes) ;; *) echo "kind: mirror or eyes" >&2; exit 2 ;; esac
case "$size" in *[!0-9x]*|x*|*x) echo "size: WIDTHxHEIGHT" >&2; exit 2 ;; esac
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
head -c 2000000 > "$tmp/frame.json"
if ! VK_ICD_FILENAMES=/usr/share/vulkan/icd.d/intel_icd.json __GLX_VENDOR_LIBRARY_NAME=mesa \
        timeout 60 nice -n 5 xvfb-run -a -s "-screen 0 ${size}x24" \
        /srv/aether-world/godot/Godot_v4.8-stable_linux.x86_64 --path /srv/aether-world/render/spectator \
        --rendering-driver vulkan --resolution "$size" -- "--$kind-shot" "$tmp/frame.json" --out "$tmp/out.png" \
        > "$tmp/log" 2>&1; then
    tail -n 20 "$tmp/log" >&2
    exit 1
fi
grep -q "Intel" "$tmp/log" || { echo "not drawn on the Intel GPU:" >&2; grep -i "vulkan\|opengl" "$tmp/log" >&2; exit 1; }
cat "$tmp/out.png"
