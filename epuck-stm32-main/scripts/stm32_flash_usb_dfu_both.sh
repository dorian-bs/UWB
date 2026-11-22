#!/usr/bin/env bash
# Flash both STM32 boards (board 1 = TxDebug, board 2 = RxDebug) in USB DFU mode at the same time.
# Roles are swappable at runtime, so which physical board gets which image does not matter:
# the first device (sorted by USB path) gets board 1 and the second board 2. SWAP=1 reverses that.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if ! command -v dfu-util >/dev/null 2>&1; then
  echo "dfu-util not found. Install with: brew install dfu-util" >&2
  exit 1
fi

paths=()
while IFS= read -r path; do
  paths+=("${path}")
done < <(dfu-util -l | grep -i "0483:df11" | grep 'alt=0' | sed -n 's/.*path="\([^"]*\)".*/\1/p' | sort -u)

if [[ ${#paths[@]} -ne 2 ]]; then
  cat >&2 <<EOF
Expected exactly 2 STM32 DFU devices, found ${#paths[@]}.

Put each board in system bootloader mode:
1) Hold BOOT button.
2) Press and release RESET while BOOT is held.
3) Release BOOT.
Then re-run the command.
EOF
  exit 1
fi

tx_path="${paths[0]}"
rx_path="${paths[1]}"
if [[ "${SWAP:-0}" == "1" ]]; then
  tx_path="${paths[1]}"
  rx_path="${paths[0]}"
fi

echo "Board 1 (TxDebug) -> USB path ${tx_path}"
echo "Board 2 (RxDebug) -> USB path ${rx_path}"

DFU_PATH="${tx_path}" bash "${ROOT_DIR}/scripts/stm32_flash_usb_dfu.sh" TxDebug > >(sed 's/^/[board1] /') 2>&1 &
tx_pid=$!
DFU_PATH="${rx_path}" bash "${ROOT_DIR}/scripts/stm32_flash_usb_dfu.sh" RxDebug > >(sed 's/^/[board2] /') 2>&1 &
rx_pid=$!

status=0
wait "${tx_pid}" || status=1
wait "${rx_pid}" || status=1
exit "${status}"
