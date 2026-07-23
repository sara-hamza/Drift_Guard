#!/usr/bin/env bash
# Introduce (or undo) a deliberate configuration drift on r1 — the Phase-5 demo.
#
# Changes r1's ethernet-1/1 address away from the design NetBox holds, which the
# platform should report as a HIGH `ipv4` drift event on the next pipeline run.
# Restoring it flips that same event to `resolved` rather than creating a new one.
#
#   ./inject-drift.sh inject     10.0.12.1/30 -> 10.0.12.5/30   (drift appears)
#   ./inject-drift.sh restore    10.0.12.5/30 -> 10.0.12.1/30   (drift resolves)
#
# The platform is read-only, so nothing here is part of it — this is the operator
# standing in for a human making an out-of-process change on the device.
set -euo pipefail

INTENDED="10.0.12.1/30"
DRIFTED="10.0.12.5/30"

case "${1:-}" in
  inject)  from="$INTENDED"; to="$DRIFTED" ;;
  restore) from="$DRIFTED";  to="$INTENDED" ;;
  *) echo "usage: $0 {inject|restore}" >&2; exit 2 ;;
esac

echo "r1 ethernet-1/1: ${from} -> ${to}"
docker exec -i clab-drift-lab-r1 sr_cli -d << EOF
enter candidate
delete / interface ethernet-1/1 subinterface 0 ipv4 address ${from}
set / interface ethernet-1/1 subinterface 0 ipv4 address ${to}
commit save
EOF

cat <<'NOTE'

Next steps:
  1. Let Oxidized back up the change (or `docker restart oxidized` to force a cycle).
  2. Trigger the pipeline:
       curl -X POST http://localhost:8081/api/v1/sync \
            -H 'Content-Type: application/json' -d '{"type":"all"}'
  3. Watch it land: http://localhost:5173
NOTE
