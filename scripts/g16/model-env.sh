#!/bin/bash
# One-time (12-13): the model server reads its tunable settings (context, cache type, GPU layers) from
# /srv/aether/model.env, a file its owner can edit without root. Run on the G16:   sudo bash ~/model-env.sh
# It does not restart the server; Claude restarts it when Aether is between thoughts.
set -euo pipefail
UNIT=/etc/systemd/system/aether-model.service
[ -f /srv/aether/model.env ] || { echo "missing /srv/aether/model.env"; exit 1; }
cp "$UNIT" "$UNIT.bak-$(date +%m%d%H%M)"
sed -i -E 's/ -c [0-9]+//; s/ -ngl [0-9]+//; s/ --cache-type-k [a-z0-9_]+//; s/ --cache-type-v [a-z0-9_]+//' "$UNIT"
grep -q '^EnvironmentFile=' "$UNIT" || sed -i 's|^User=|EnvironmentFile=/srv/aether/model.env\nUser=|' "$UNIT"
systemctl daemon-reload
echo "--- the service now:"; grep -E '^(EnvironmentFile|User|ExecStart)=' "$UNIT"
echo "Done. Tell Claude; it restarts the server when Aether is idle."
