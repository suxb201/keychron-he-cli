# keychron-he-cli

Zero-dependency macOS command-line tool for **Keychron Hall Effect keyboards** (built and tested on **Keychron K2 HE ANSI RGB**, `VID=0x3434`, `PID=0x0E20`).

Communicates directly with the keyboard's QMK USB Raw HID interface (`UsagePage=0xFF60`, `Usage=0x61`) via native macOS `IOKit` (`ctypes`) — **no WebHID browser launcher, no `hidapi`, no third-party Python packages required**.

## Features

- **Magnetic Sensor Diagnostics (`status`, `heatmap`, `watch`)**:
  - Inspect live 12-bit Hall ADC values, RAM vs. EEPROM zero/full-travel baselines, drift heatmaps, and idle phantom-travel warnings across all 84 keys.
  - Real-time `watch` stream to diagnose external magnetic interference (e.g., placing an HE keyboard on a MacBook).
- **Actuation & Profile Management (`profiles`, `set-actuation`, `select-profile`, `reset-profile`, `backup`)**:
  - Decode all 3 onboard profiles (global settings, per-key overrides, DKS/OKMC, SOCD).
  - Configure Regular (static) or Rapid Trigger actuation globally or per-key, with automatic EEPROM save and read-back verification.
  - Export complete JSON backups of raw profile bytes and 84-key calibration snapshots.
- **Terminal Calibration (`calibrate`)**:
  - Interactive 84-key full-travel calibration directly in the terminal with live progress tracking.
- **Guarded QMK Build & DFU Flash (`verify-fw`, `build-fw`, `flash-fw`)**:
  - Hard safety gates before calling `dfu-util`: validates Cortex-M4 vector table (`SP` in SRAM, odd Thumb `Reset_Handler` in Flash), 256 KB flash size bounds, `0483:DF11` DFU suffix, sibling `.hex`/`.elf` start addresses, and target DFU `alt=0` flash layout.
  - Locks DFU flashing strictly to `0x08000000:leave` (prevents accidental offset-address flashes that require pulling the Spacebar to hit the PCB Reset button), then waits for USB Raw HID re-enumeration to verify the new firmware booted cleanly.

## Requirements

- **macOS** (uses native `CoreFoundation` and `IOKit`)
- **Python 3.9+** (standard library only)
- Keyboard connected over **USB Cable mode**
- Optional (for firmware building/flashing): `dfu-util` and official Arm GNU Toolchain (`arm-none-eabi-gcc` with newlib headers)

## Installation

Run directly from the repository:

```bash
chmod +x keychron-he-cli keychron_he_cli.py
./keychron-he-cli status
```

Or install as a CLI entrypoint:

```bash
pip install -e .
keychron-he-cli status
```

## Usage

### Read-Only Diagnostics

```bash
# Quick health check: firmware version, active profile, ADC range, magnetic/phantom alerts
keychron-he-cli status

# 2D 84-key live ADC & baseline drift heatmap (add --calib for full RAM/EEPROM table)
keychron-he-cli heatmap
keychron-he-cli heatmap --calib

# Decode all 3 onboard profiles
keychron-he-cli profiles

# Stream live ADC values for edge/corner keys (Ctrl+C to stop)
keychron-he-cli watch --keys LSHFT,LCTL,CAPS,END,UP,DOWN,RGHT

# Export profiles and 84-key calibration snapshot to JSON
keychron-he-cli backup backup.json
```

### Configuration & Calibration (Writes to Keyboard)

```bash
# Set Profile 0 global actuation to static 1.0mm and clear all per-key overrides
keychron-he-cli set-actuation --profile 0 --mode regular --act 1.0 --clear-overrides

# Override modifier keys to 0.6mm on Profile 0
keychron-he-cli set-actuation --profile 0 --mode regular --act 0.6 --keys LSHFT,RSHFT,LCTL,LOPT,LCMD,RCMD

# Switch active profile or reset a profile to factory defaults
keychron-he-cli select-profile 0
keychron-he-cli reset-profile 1

# Run interactive 84-key terminal calibration (recommended on a magnetically clean desk)
keychron-he-cli calibrate
```

### Guarded Firmware Verification, Build & DFU Flash

```bash
# Static safety verification of a compiled STM32F401 K2 HE binary
keychron-he-cli verify-fw --qmk-repo /path/to/qmk_firmware

# Compile with a validated Arm GNU Toolchain (with newlib headers) + auto-verify
keychron-he-cli build-fw \
  --qmk-repo /path/to/qmk_firmware \
  --toolchain-bin /path/to/arm-gnu-toolchain/bin

# Put keyboard into DFU mode (Cable mode -> unplug -> hold Esc -> plug USB), then flash safely
keychron-he-cli flash-fw --qmk-repo /path/to/qmk_firmware
```

Environment variables supported so you don't have to repeat paths:
- `KEYCHRON_QMK_REPO` — default `--qmk-repo` directory
- `KEYCHRON_ARM_TOOLCHAIN_BIN` — default `--toolchain-bin` directory

Other Keychron HE PIDs can be targeted with global `--vid 0x3434 --pid 0xXXXX` flags (note: the 84-key layout map currently targets K2 HE ANSI).

## Protocol Reference

Raw HID command IDs and profile/calibration structs are based on Keychron's open-source QMK Hall Effect implementation (`keychron_raw_hid.c`, `analog_matrix.c`, `profile.c`).

## Testing

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT
