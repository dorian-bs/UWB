#!/usr/bin/env bash
# Default: live dashboard on the two STM32 boards over USB (dual-serial), ports auto-detected.
#   bash scripts/run_dashboard.sh                  # two STM32 boards
#   bash scripts/run_dashboard.sh --swap           # swap TX/RX roles of the two ports
#   bash scripts/run_dashboard.sh --source demo    # any explicit uwb-lab arguments are passed through
# Override ports with UWB_SERIAL_PORT (initiator) and UWB_RESPONDER_PORT (responder).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${ROOT_DIR}/.venv/bin/python"

if [[ ! -x "${ROOT_DIR}/.venv/bin/uwb-lab" ]]; then
  echo "Host environment not found. Run: bash scripts/setup_macos.sh" >&2
  exit 1
fi

cd "${ROOT_DIR}"

swap=0
if [[ "${1:-}" == "--swap" ]]; then
  swap=1
  shift
fi

if [[ $# -gt 0 ]]; then
  exec "${ROOT_DIR}/.venv/bin/uwb-lab" "$@"
fi

if [[ -z "${UWB_SERIAL_PORT:-}" || -z "${UWB_RESPONDER_PORT:-}" ]]; then
  ports=()
  while IFS= read -r line; do
    [[ -n "${line}" ]] && ports+=("${line}")
  done < <(
    "${PY}" - <<'PYEOF'
from serial.tools import list_ports

found = sorted(p.device for p in list_ports.comports() if p.vid == 0x0483 and p.device.startswith("/dev/cu."))
print("\n".join(found))
PYEOF
  )
  if [[ ${#ports[@]} -ne 2 ]]; then
    echo "Expected exactly 2 STM32 USB serial ports, found ${#ports[@]}:" >&2
    for p in ${ports[@]+"${ports[@]}"}; do echo "  ${p}" >&2; done
    echo "Plug in both boards, or set UWB_SERIAL_PORT and UWB_RESPONDER_PORT." >&2
    exit 1
  fi
  if [[ ${swap} -eq 1 ]]; then
    UWB_SERIAL_PORT="${ports[1]}"
    UWB_RESPONDER_PORT="${ports[0]}"
  else
    UWB_SERIAL_PORT="${ports[0]}"
    UWB_RESPONDER_PORT="${ports[1]}"
  fi
fi

echo "Initiator (TX): ${UWB_SERIAL_PORT}"
echo "Responder (RX): ${UWB_RESPONDER_PORT}"
exec "${ROOT_DIR}/.venv/bin/uwb-lab" --source dual-serial \
  --serial-port "${UWB_SERIAL_PORT}" --responder-port "${UWB_RESPONDER_PORT}"
