#!/usr/bin/env python3
"""Keychron Hall Effect (K2 HE) USB Raw HID CLI for macOS (IOKit, zero external deps)."""

import argparse
import ctypes
import ctypes.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# Keychron K2 HE ANSI RGB defaults (overridable via --vid / --pid)
DEFAULT_VID = 0x3434
DEFAULT_PID = 0x0E20
RAW_USAGE_PAGE = 0xFF60
RAW_USAGE = 0x61

MATRIX_ROWS = 6
MATRIX_COLS = 16

# ANSI 84-key mask from keyboards/keychron/k2_he/ansi/ansi.c
ANSI84_MASK = [
    0b1111111111111111,
    0b0111111111111111,
    0b0111111111111111,
    0b0011111111111111,
    0b0111111111111101,
    0b0111111001000111,
]

KEY_NAMES = {
    (0, 0): "ESC", (0, 1): "F1", (0, 2): "F2", (0, 3): "F3", (0, 4): "F4", (0, 5): "F5",
    (0, 6): "F6", (0, 7): "F7", (0, 8): "F8", (0, 9): "F9", (0, 10): "F10", (0, 11): "F11",
    (0, 12): "F12", (0, 13): "SNAP", (0, 14): "DEL", (0, 15): "RGB",
    (1, 0): "`", (1, 1): "1", (1, 2): "2", (1, 3): "3", (1, 4): "4", (1, 5): "5",
    (1, 6): "6", (1, 7): "7", (1, 8): "8", (1, 9): "9", (1, 10): "0", (1, 11): "-",
    (1, 12): "=", (1, 13): "BSPC", (1, 14): "PGUP",
    (2, 0): "TAB", (2, 1): "Q", (2, 2): "W", (2, 3): "E", (2, 4): "R", (2, 5): "T",
    (2, 6): "Y", (2, 7): "U", (2, 8): "I", (2, 9): "O", (2, 10): "P", (2, 11): "[",
    (2, 12): "]", (2, 13): "\\", (2, 14): "PGDN",
    (3, 0): "CAPS", (3, 1): "A", (3, 2): "S", (3, 3): "D", (3, 4): "F", (3, 5): "G",
    (3, 6): "H", (3, 7): "J", (3, 8): "K", (3, 9): "L", (3, 10): ";", (3, 11): "'",
    (3, 12): "ENT", (3, 13): "HOME",
    (4, 0): "LSHFT", (4, 2): "Z", (4, 3): "X", (4, 4): "C", (4, 5): "V", (4, 6): "B",
    (4, 7): "N", (4, 8): "M", (4, 9): ",", (4, 10): ".", (4, 11): "/", (4, 12): "RSHFT",
    (4, 13): "UP", (4, 14): "END",
    (5, 0): "LCTL", (5, 1): "LOPT", (5, 2): "LCMD", (5, 6): "SPC", (5, 9): "RCMD",
    (5, 10): "FN", (5, 11): "RCTL", (5, 12): "LEFT", (5, 13): "DOWN", (5, 14): "RGHT",
}

SHORT_NAMES = {
    "SNAP": "SNP", "BSPC": "BSP", "PGUP": "PGU", "PGDN": "PGD", "CAPS": "CAP",
    "HOME": "HOM", "LSHFT": "LSF", "RSHFT": "RSF", "LCTL": "LCT", "LOPT": "LOP",
    "LCMD": "LCM", "RCMD": "RCM", "RCTL": "RCT", "LEFT": "LFT", "DOWN": "DWN", "RGHT": "RGT",
}

ALIASES = {
    "LSHIFT": "LSHFT", "RSHIFT": "RSHFT", "LCTRL": "LCTL", "RCTRL": "RCTL",
    "LALT": "LOPT", "SPACE": "SPC", "ENTER": "ENT", "RETURN": "ENT",
    "BACKSPACE": "BSPC", "RIGHT": "RGHT", "DELETE": "DEL", "GRAVE": "`",
}

NAME_TO_RC = {name.upper(): rc for rc, name in KEY_NAMES.items()}
for short_orig, short_abbr in SHORT_NAMES.items():
    if short_orig in NAME_TO_RC:
        NAME_TO_RC[short_abbr.upper()] = NAME_TO_RC[short_orig]
for alias, target in ALIASES.items():
    if target in NAME_TO_RC:
        NAME_TO_RC[alias.upper()] = NAME_TO_RC[target]

MODE_TO_ID = {"global": 0, "regular": 1, "static": 1, "rapid": 2, "rt": 2}
MODE_NAMES = {0: "GLOBAL", 1: "REGULAR(Static)", 2: "RAPID_TRIGGER", 3: "DKS", 4: "GAMEPAD", 5: "TOGGLE"}

# Raw HID command IDs (keychron_raw_hid.c & analog_matrix.c)
KC_GET_PROTOCOL_VERSION = 0xA0
KC_GET_FIRMWARE_VERSION = 0xA1
KC_GET_SUPPORT_FEATURE = 0xA2
KC_GET_DEFAULT_LAYER = 0xA3
KC_ANALOG_MATRIX = 0xA9

AMC_GET_VERSION = 0x01
AMC_GET_PROFILES_INFO = 0x10
AMC_SELECT_PROFILE = 0x11
AMC_GET_PROFILE_RAW = 0x12
AMC_SET_TRAVEL = 0x14
AMC_RESET_PROFILE = 0x1E
AMC_SAVE_PROFILE = 0x1F
AMC_GET_REALTIME_TRAVEL = 0x30
AMC_CALIBRATE = 0x40
AMC_GET_CALIBRATE_STATE = 0x41
AMC_GET_CALIBRATED_VALUE = 0x42

CALIB_ZERO_TRAVEL_MANUAL = 0x02
CALIB_FULL_TRAVEL_MANUAL = 0x03
CALIB_SAVE_AND_EXIT = 0x04

STOCK_ADC_MIN = 1200
STOCK_ADC_MAX = 3500

# Guarded STM32F401xC DFU firmware constants (matches QMK bootloader.mk: stm32-dfu)
DEFAULT_QMK_TARGET = "keychron/k2_he/ansi:keychron"
DEFAULT_FW_BASENAME = "keychron_k2_he_ansi_keychron"
STM32_FLASH_BASE = 0x08000000
STM32_FLASH_SIZE = 256 * 1024
STM32_SRAM_BASE = 0x20000000
STM32_SRAM_SIZE = 64 * 1024
STM32_DFU_VID_PID = "0483:df11"


def _setup_iokit():
    if sys.platform != "darwin":
        raise RuntimeError("Direct IOKit USB Raw HID access is currently macOS-only.")

    cf = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreFoundation"))
    iokit = ctypes.cdll.LoadLibrary(ctypes.util.find_library("IOKit"))

    c_void_p = ctypes.c_void_p
    i32 = ctypes.c_int32

    cf.CFStringCreateWithCString.argtypes = [c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFStringCreateWithCString.restype = c_void_p
    cf.CFNumberCreate.argtypes = [c_void_p, ctypes.c_int, c_void_p]
    cf.CFNumberCreate.restype = c_void_p
    cf.CFDictionaryCreateMutable.argtypes = [c_void_p, ctypes.c_long, c_void_p, c_void_p]
    cf.CFDictionaryCreateMutable.restype = c_void_p
    cf.CFDictionarySetValue.argtypes = [c_void_p, c_void_p, c_void_p]
    cf.CFSetGetCount.argtypes = [c_void_p]
    cf.CFSetGetCount.restype = ctypes.c_long
    cf.CFSetGetValues.argtypes = [c_void_p, ctypes.POINTER(c_void_p)]
    cf.CFRunLoopGetCurrent.restype = c_void_p
    cf.CFRunLoopRunInMode.argtypes = [c_void_p, ctypes.c_double, ctypes.c_bool]
    cf.CFRunLoopRunInMode.restype = i32

    iokit.IOHIDManagerCreate.argtypes = [c_void_p, ctypes.c_uint32]
    iokit.IOHIDManagerCreate.restype = c_void_p
    iokit.IOHIDManagerSetDeviceMatching.argtypes = [c_void_p, c_void_p]
    iokit.IOHIDManagerOpen.argtypes = [c_void_p, ctypes.c_uint32]
    iokit.IOHIDManagerOpen.restype = i32
    iokit.IOHIDManagerCopyDevices.argtypes = [c_void_p]
    iokit.IOHIDManagerCopyDevices.restype = c_void_p
    iokit.IOHIDManagerClose.argtypes = [c_void_p, ctypes.c_uint32]
    iokit.IOHIDManagerClose.restype = i32

    iokit.IOHIDDeviceOpen.argtypes = [c_void_p, ctypes.c_uint32]
    iokit.IOHIDDeviceOpen.restype = i32
    iokit.IOHIDDeviceClose.argtypes = [c_void_p, ctypes.c_uint32]
    iokit.IOHIDDeviceClose.restype = i32
    iokit.IOHIDDeviceScheduleWithRunLoop.argtypes = [c_void_p, c_void_p, c_void_p]
    iokit.IOHIDDeviceUnscheduleFromRunLoop.argtypes = [c_void_p, c_void_p, c_void_p]
    iokit.IOHIDDeviceSetReport.argtypes = [c_void_p, ctypes.c_int, ctypes.c_long, c_void_p, ctypes.c_long]
    iokit.IOHIDDeviceSetReport.restype = i32

    report_cb = ctypes.CFUNCTYPE(
        None, c_void_p, i32, c_void_p, ctypes.c_int, ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint8), ctypes.c_long,
    )
    iokit.IOHIDDeviceRegisterInputReportCallback.argtypes = [
        c_void_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_long, report_cb, c_void_p,
    ]
    return cf, iokit, report_cb


class KeychronHID:
    def __init__(self, vid=DEFAULT_VID, pid=DEFAULT_PID, usage_page=RAW_USAGE_PAGE, usage=RAW_USAGE):
        self.vid = vid
        self.pid = pid
        self.cf, self.iokit, report_cb = _setup_iokit()
        self.kCFRunLoopDefaultMode = ctypes.c_void_p.in_dll(self.cf, "kCFRunLoopDefaultMode")
        key_cbs = ctypes.c_void_p.in_dll(self.cf, "kCFTypeDictionaryKeyCallBacks")
        val_cbs = ctypes.c_void_p.in_dll(self.cf, "kCFTypeDictionaryValueCallBacks")

        self.mgr = self.iokit.IOHIDManagerCreate(None, 0)
        d = self.cf.CFDictionaryCreateMutable(None, 0, ctypes.byref(key_cbs), ctypes.byref(val_cbs))
        for k, v in [("VendorID", vid), ("ProductID", pid), ("PrimaryUsagePage", usage_page), ("PrimaryUsage", usage)]:
            ks = self.cf.CFStringCreateWithCString(None, k.encode("utf-8"), 0x08000100)
            nv = ctypes.c_int32(v)
            kn = self.cf.CFNumberCreate(None, 3, ctypes.byref(nv))
            self.cf.CFDictionarySetValue(d, ks, kn)
        self.iokit.IOHIDManagerSetDeviceMatching(self.mgr, d)
        ret = self.iokit.IOHIDManagerOpen(self.mgr, 0)
        if ret != 0:
            raise RuntimeError(f"IOHIDManagerOpen failed: 0x{ret & 0xFFFFFFFF:08x}")
        dev_set = self.iokit.IOHIDManagerCopyDevices(self.mgr)
        if not dev_set or self.cf.CFSetGetCount(dev_set) == 0:
            self.iokit.IOHIDManagerClose(self.mgr, 0)
            raise RuntimeError(
                f"No Keychron HE USB Raw HID device found (VID=0x{vid:04x}, PID=0x{pid:04x}). "
                "Make sure the keyboard is connected over USB and switched to Cable mode."
            )
        count = self.cf.CFSetGetCount(dev_set)
        devs = (ctypes.c_void_p * count)()
        self.cf.CFSetGetValues(dev_set, devs)
        self.dev = devs[0]
        ret = self.iokit.IOHIDDeviceOpen(self.dev, 0)
        if ret != 0:
            self.iokit.IOHIDManagerClose(self.mgr, 0)
            raise RuntimeError(f"IOHIDDeviceOpen failed: 0x{ret & 0xFFFFFFFF:08x}")

        self.in_buf = (ctypes.c_uint8 * 64)()
        self.responses = []
        self._cb = report_cb(self._on_report)
        self.iokit.IOHIDDeviceRegisterInputReportCallback(self.dev, self.in_buf, 64, self._cb, None)
        self.iokit.IOHIDDeviceScheduleWithRunLoop(self.dev, self.cf.CFRunLoopGetCurrent(), self.kCFRunLoopDefaultMode)

    def _on_report(self, ctx, res, sender, rtype, rid, report, rlen):
        self.responses.append(bytes(report[:rlen]))

    def send_recv(self, payload, timeout=0.6):
        buf = (ctypes.c_uint8 * 32)()
        for i, b in enumerate(payload[:32]):
            buf[i] = b & 0xFF
        self.responses.clear()
        ret = self.iokit.IOHIDDeviceSetReport(self.dev, 1, 0, buf, 32)
        if ret != 0:
            raise RuntimeError(f"IOHIDDeviceSetReport failed: 0x{ret & 0xFFFFFFFF:08x}")
        deadline = time.time() + timeout
        while time.time() < deadline and not self.responses:
            self.cf.CFRunLoopRunInMode(self.kCFRunLoopDefaultMode, 0.015, True)
        return self.responses[0] if self.responses else None

    def close(self):
        self.iokit.IOHIDDeviceUnscheduleFromRunLoop(self.dev, self.cf.CFRunLoopGetCurrent(), self.kCFRunLoopDefaultMode)
        self.iokit.IOHIDDeviceClose(self.dev, 0)
        self.iokit.IOHIDManagerClose(self.mgr, 0)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # --- High-level protocol helpers ---

    def get_info(self):
        proto = self.send_recv([KC_GET_PROTOCOL_VERSION])
        fw_r = self.send_recv([KC_GET_FIRMWARE_VERSION])
        layer_r = self.send_recv([KC_GET_DEFAULT_LAYER])
        amv_r = self.send_recv([KC_ANALOG_MATRIX, AMC_GET_VERSION])
        prof_r = self.send_recv([KC_ANALOG_MATRIX, AMC_GET_PROFILES_INFO])
        cal_r = self.send_recv([KC_ANALOG_MATRIX, AMC_GET_CALIBRATE_STATE])
        return {
            "protocol_version": proto[1] if proto else None,
            "firmware_version": fw_r[1:].split(b"\x00")[0].decode("ascii", errors="replace") if fw_r else None,
            "default_layer": layer_r[1] if layer_r else None,
            "analog_matrix_version": amv_r[2] if amv_r else None,
            "current_profile": prof_r[2] if prof_r else None,
            "profile_count": prof_r[3] if prof_r else 3,
            "profile_size": (prof_r[4] | (prof_r[5] << 8)) if prof_r else 860,
            "okmc_count": prof_r[6] if prof_r else 20,
            "socd_count": prof_r[7] if prof_r else 20,
            "calibrated_mask": cal_r[2] if cal_r else None,
            "cali_state": cal_r[3] if cal_r else None,
        }

    def get_profile_raw(self, prof_idx, prof_size=860):
        raw = bytearray()
        off = 0
        while off < prof_size:
            chunk = min(26, prof_size - off)
            resp = self.send_recv([KC_ANALOG_MATRIX, AMC_GET_PROFILE_RAW, prof_idx, off & 0xFF, (off >> 8) & 0xFF, chunk])
            if not resp:
                raise RuntimeError(f"Failed to read Profile {prof_idx} at offset={off}")
            raw.extend(resp[6 : 6 + chunk])
            off += chunk
        return bytes(raw)

    def read_key_realtime(self, row, col):
        rt = self.send_recv([KC_ANALOG_MATRIX, AMC_GET_REALTIME_TRAVEL, row, col])
        if not rt or rt[2] != 0:
            return None
        return {
            "r": row,
            "c": col,
            "key": KEY_NAMES.get((row, col), f"({row},{col})"),
            "travel_01mm": rt[5],
            "travel_raw": rt[6],
            "live_val": rt[7] | (rt[8] << 8),
            "ram_zero": rt[9] | (rt[10] << 8),
            "ram_full": rt[11] | (rt[12] << 8),
            "pressed": rt[13] == 0x11,
        }

    def read_key_calibrated(self, row, col):
        cal = self.send_recv([KC_ANALOG_MATRIX, AMC_GET_CALIBRATED_VALUE, row, col])
        if not cal or cal[4] != 0:
            return None
        return {
            "saved_zero": cal[5] | (cal[6] << 8),
            "saved_full": cal[7] | (cal[8] << 8),
            "scale": round(struct.unpack("<f", cal[9:13])[0], 4),
        }

    def read_all_keys(self, include_calib=False):
        keys = []
        for r in range(MATRIX_ROWS):
            for c in range(MATRIX_COLS):
                if not (ANSI84_MASK[r] & (1 << c)):
                    continue
                k = self.read_key_realtime(r, c)
                if not k:
                    continue
                if include_calib:
                    cal = self.read_key_calibrated(r, c)
                    if cal:
                        k.update(cal)
                keys.append(k)
        return keys

    def get_calibrate_state(self):
        r = self.send_recv([KC_ANALOG_MATRIX, AMC_GET_CALIBRATE_STATE])
        if not r:
            return None
        rows = []
        for i in range(MATRIX_ROWS):
            b = r[4 + i * 3 : 4 + (i + 1) * 3]
            rows.append(b[0] | (b[1] << 8) | (b[2] << 16))
        return {"calibrated_mask": r[2], "cali_state": r[3], "done_mask": rows}

    def set_travel(self, prof_idx, mode, act_pt_01mm, rt_press_01mm, rt_release_01mm, entire, row_masks=None):
        payload = [
            KC_ANALOG_MATRIX,
            AMC_SET_TRAVEL,
            prof_idx,
            mode,
            act_pt_01mm,
            rt_press_01mm,
            rt_release_01mm,
            1 if entire else 0,
        ]
        if not entire:
            masks = row_masks or ANSI84_MASK
            for m in masks:
                payload.extend([m & 0xFF, (m >> 8) & 0xFF, (m >> 16) & 0xFF])
        resp = self.send_recv(payload)
        return bool(resp and resp[2] == 0)

    def save_profile(self, prof_idx):
        resp = self.send_recv([KC_ANALOG_MATRIX, AMC_SAVE_PROFILE, prof_idx])
        return bool(resp and resp[2] == 0)

    def select_profile(self, prof_idx):
        resp = self.send_recv([KC_ANALOG_MATRIX, AMC_SELECT_PROFILE, prof_idx])
        return bool(resp and resp[2] == 0)

    def reset_profile(self, prof_idx):
        resp = self.send_recv([KC_ANALOG_MATRIX, AMC_RESET_PROFILE, prof_idx])
        return bool(resp and resp[2] == 0)

    def set_calibrate(self, state):
        resp = self.send_recv([KC_ANALOG_MATRIX, AMC_CALIBRATE, state])
        return bool(resp and resp[2] == 0)


def decode_key_cfg(b4):
    val = struct.unpack("<I", b4)[0]
    return {
        "mode": val & 0x3,
        "act_pt": (val >> 2) & 0x3F,
        "rt_press": (val >> 8) & 0x3F,
        "rt_release": (val >> 14) & 0x3F,
        "adv_mode": (val >> 20) & 0xF,
        "adv_data": (val >> 24) & 0xFF,
    }


def decode_profile(raw):
    g = decode_key_cfg(raw[0:4])
    overrides = {}
    for r in range(MATRIX_ROWS):
        for c in range(MATRIX_COLS):
            if not (ANSI84_MASK[r] & (1 << c)):
                continue
            off = 4 + (r * MATRIX_COLS + c) * 4
            kc = decode_key_cfg(raw[off : off + 4])
            if any(kc.values()):
                overrides[(r, c)] = kc
    okmc_count = sum(1 for i in range(20) if any(raw[388 + i * 19 : 388 + (i + 1) * 19]))
    socds = []
    for i in range(20):
        b = raw[768 + i * 3 : 768 + (i + 1) * 3]
        if any(b):
            r1, c1 = b[0] & 7, b[0] >> 3
            r2, c2 = b[1] & 7, b[1] >> 3
            socds.append((KEY_NAMES.get((r1, c1), f"{r1},{c1}"), KEY_NAMES.get((r2, c2), f"{r2},{c2}"), b[2]))
    name = raw[828:858].split(b"\x00")[0].decode("utf-8", errors="replace")
    return {"name": name, "global": g, "overrides": overrides, "okmc_count": okmc_count, "socds": socds}


def short_name(rc):
    nm = KEY_NAMES[rc]
    return SHORT_NAMES.get(nm, nm)


def parse_key_list(keys_str):
    rcs = []
    for tok in keys_str.split(","):
        tok = tok.strip().upper()
        if not tok:
            continue
        if tok not in NAME_TO_RC:
            raise ValueError(f"Unknown key name: {tok!r} (examples: LSHFT,LCTL,END,UP,W,A,S,D)")
        rcs.append(NAME_TO_RC[tok])
    return rcs


def print_2d_map(title, by_rc, fmt_fn):
    print(f"\n=== {title} ===")
    for r in range(MATRIX_ROWS):
        cells = []
        for c in range(MATRIX_COLS):
            if (r, c) in by_rc:
                cells.append(fmt_fn((r, c), by_rc[(r, c)]))
            else:
                cells.append("         ")
        print(f"R{r}: " + " ".join(cells))


def _open_device(args):
    return KeychronHID(vid=args.vid, pid=args.pid)


# --- Subcommands ---

def cmd_status(args):
    with _open_device(args) as dev:
        info = dev.get_info()
        keys = dev.read_all_keys(include_calib=False)
        prof_raw = dev.get_profile_raw(info["current_profile"], info["profile_size"])
        prof = decode_profile(prof_raw)

    lives = [k["live_val"] for k in keys]
    high_mag = [k for k in keys if k["live_val"] >= 3350]
    warn_mag = [k for k in keys if 3200 <= k["live_val"] < 3350]
    phantom = [k for k in keys if k["travel_01mm"] > 0 or k["pressed"]]
    fallback900 = [k for k in keys if (k["ram_zero"] - k["ram_full"]) == 900]

    layer_name = {0: "Mac (Layer 0)", 2: "Win (Layer 2)"}.get(info["default_layer"], f"Layer {info['default_layer']}")
    g = prof["global"]
    print(f"Device      : Keychron HE (VID=0x{args.vid:04X}, PID=0x{args.pid:04X})")
    print(f"Firmware    : {info['firmware_version']} (proto={info['protocol_version']}, analog_v={info['analog_matrix_version']})")
    print(f"Layer       : {layer_name}")
    print(
        f"Profile     : #{info['current_profile']} (name={prof['name']!r}) | "
        f"Global: {MODE_NAMES.get(g['mode'])} act={g['act_pt']/10:.1f}mm "
        f"RT={g['rt_press']/10:.1f}/{g['rt_release']/10:.1f}mm"
    )
    if prof["overrides"]:
        acts = sorted({v["act_pt"] / 10.0 for v in prof["overrides"].values() if v["act_pt"]})
        print(f"Overrides   : {len(prof['overrides'])} keys overridden (actuation values: {acts} mm)")
    else:
        print("Overrides   : 0 (all keys follow global)")
    print(f"Calibration : mask=0x{info['calibrated_mask']:02x}, state={info['cali_state']} | fallback-900 keys in RAM: {len(fallback900)}")
    print(f"Live ADC    : min={min(lives)}, max={max(lives)}, avg={sum(lives)/len(lives):.1f} (stock cutoff window: {STOCK_ADC_MIN}~{STOCK_ADC_MAX})")

    if high_mag:
        print(f"[CRITICAL] Strong external magnetic field near/above 3500 ({len(high_mag)} keys): " + ", ".join(f"{k['key']}={k['live_val']}" for k in high_mag))
    elif warn_mag:
        print(f"[WARN] Moderate external magnetic bias ({len(warn_mag)} keys): " + ", ".join(f"{k['key']}={k['live_val']}" for k in warn_mag))
    else:
        print("[OK] All 84 keys show normal idle magnetic readings.")

    if phantom:
        print(f"[WARN] Non-zero idle travel / phantom press ({len(phantom)} keys): " + ", ".join(f"{k['key']}={k['travel_01mm']/10:.1f}mm" for k in phantom))
    else:
        print("[OK] All 84 keys report 0.0 mm idle travel.")


def cmd_heatmap(args):
    with _open_device(args) as dev:
        keys = dev.read_all_keys(include_calib=args.calib)
    by_rc = {(k["r"], k["c"]): k for k in keys}

    print_2d_map(
        "LIVE ADC (! >=3350 strong bias, * >=3200 moderate bias)",
        by_rc,
        lambda rc, k: f"{short_name(rc):>3}:{k['live_val']:4d}{'!' if k['live_val']>=3350 else ('*' if k['live_val']>=3200 else ' ')}",
    )
    print_2d_map(
        "DRIFT = LIVE - RAM_ZERO (+elevated / -depressed; normal idle ~ +20 deadzone)",
        by_rc,
        lambda rc, k: (
            lambda df: f"{short_name(rc):>3}:{df:+4d}{'!' if abs(df)>=150 else ('*' if abs(df)>=60 else ' ')}"
        )(k["live_val"] - k["ram_zero"]),
    )
    phantom = [k for k in keys if k["travel_01mm"] > 0 or k["pressed"]]
    if phantom:
        print("\n=== Non-zero idle travel ===")
        for k in phantom:
            print(f"  {k['key']:6s}: travel={k['travel_01mm']/10:.1f}mm, pressed={k['pressed']}, live={k['live_val']}, ram_zero={k['ram_zero']}")

    if args.calib:
        print(f"\n{'Key':6s} {'R,C':5s} | {'Live':5s} {'RAM_Z':5s} {'RAM_F':5s} {'Rg':4s} | {'Sav_Z':5s} {'Sav_F':5s} {'SRg':4s} | {'Trv':4s} {'Scale':6s}")
        print("-" * 76)
        for k in keys:
            print(
                f"{k['key']:6s} {k['r']},{k['c']:<3d} | {k['live_val']:5d} {k['ram_zero']:5d} {k['ram_full']:5d} {k['ram_zero']-k['ram_full']:4d} | "
                f"{k['saved_zero']:5d} {k['saved_full']:5d} {k['saved_zero']-k['saved_full']:4d} | {k['travel_01mm']/10:4.1f} {k['scale']:6.3f}"
            )


def cmd_profiles(args):
    with _open_device(args) as dev:
        info = dev.get_info()
        for pidx in range(info["profile_count"]):
            raw = dev.get_profile_raw(pidx, info["profile_size"])
            p = decode_profile(raw)
            g = p["global"]
            active = " <<< ACTIVE" if pidx == info["current_profile"] else ""
            print(f"\nProfile {pidx} (name={p['name']!r}){active}:")
            print(f"  Global : mode={MODE_NAMES.get(g['mode'])}, act={g['act_pt']/10:.1f}mm, RT_press={g['rt_press']/10:.1f}mm, RT_release={g['rt_release']/10:.1f}mm")
            groups = {}
            for rc, kc in p["overrides"].items():
                sig = (kc["mode"], kc["act_pt"], kc["rt_press"], kc["rt_release"], kc["adv_mode"])
                groups.setdefault(sig, []).append(KEY_NAMES[rc])
            print(f"  Per-key overrides ({len(p['overrides'])} keys):")
            for (m, a, rp, rr, adv), klist in groups.items():
                preview = ", ".join(klist[:12]) + (f" ... (+{len(klist)-12})" if len(klist) > 12 else "")
                print(f"    [{len(klist):2d} keys] mode={MODE_NAMES.get(m, m)}, act={a/10:.1f}mm, RT={rp/10:.1f}/{rr/10:.1f}mm, adv={adv}: {preview}")
            if p["okmc_count"] or p["socds"]:
                print(f"  OKMC: {p['okmc_count']} | SOCD: {p['socds']}")


def cmd_watch(args):
    if args.all:
        targets = [(r, c) for r in range(MATRIX_ROWS) for c in range(MATRIX_COLS) if ANSI84_MASK[r] & (1 << c)]
    elif args.keys:
        targets = parse_key_list(args.keys)
    else:
        targets = parse_key_list("LSHFT,LCTL,CAPS,LOPT,TAB,END,UP,RGHT,HOME,PGDN,DOWN,SPC")

    print(f"Watching {len(targets)} keys (Ctrl+C to stop; typical desk idle ~3020-3160, stock cutoff=3500)...")
    with _open_device(args) as dev:
        n = 0
        try:
            while True:
                row_items = []
                max_adc = 0
                for r, c in targets:
                    k = dev.read_key_realtime(r, c)
                    if not k:
                        continue
                    max_adc = max(max_adc, k["live_val"])
                    flag = "!" if k["live_val"] >= 3400 else ("*" if k["live_val"] >= 3250 else "")
                    trv = f"/{k['travel_01mm']/10:.1f}mm" if k["travel_01mm"] else ""
                    row_items.append(f"{k['key']}:{k['live_val']}{flag}{trv}")
                ts = datetime.now().strftime("%H:%M:%S")
                status = "CUTOFF!" if max_adc >= 3450 else ("MAG-HIGH" if max_adc >= 3300 else "OK")
                print(f"[{ts}] [{status:7s} max={max_adc}] " + " ".join(row_items), flush=True)
                n += 1
                if args.count and n >= args.count:
                    break
                time.sleep(args.interval)
        except KeyboardInterrupt:
            print("\nStopped watching.")


def cmd_backup(args):
    with _open_device(args) as dev:
        info = dev.get_info()
        profiles_hex = [dev.get_profile_raw(i, info["profile_size"]).hex() for i in range(info["profile_count"])]
        keys = dev.read_all_keys(include_calib=True)
    snap = {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "info": info,
        "profiles_hex": profiles_hex,
        "keys": keys,
    }
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(snap, f, indent=2, ensure_ascii=False)
    print(f"Backed up {len(profiles_hex)} profiles and {len(keys)} key calibration records to: {args.output}")


def cmd_set_actuation(args):
    mode_id = MODE_TO_ID[args.mode.lower()]
    if args.clear_overrides and mode_id == 0:
        raise ValueError("--clear-overrides requires a concrete global mode: regular or rapid")

    act_u = int(round(args.act * 10)) if args.act is not None else 0
    rt_p_u = int(round(args.rt_press * 10))
    rt_r_u = int(round(args.rt_release * 10))

    if mode_id != 0 and not (2 <= act_u <= 38):
        raise ValueError("--act must be within 0.2 .. 3.8 mm")
    if not (1 <= rt_p_u <= 39 and 1 <= rt_r_u <= 39):
        raise ValueError("--rt-press and --rt-release must be within 0.1 .. 3.9 mm")

    with _open_device(args) as dev:
        info = dev.get_info()
        prof_idx = info["current_profile"] if args.profile is None else args.profile
        if not (0 <= prof_idx < info["profile_count"]):
            raise ValueError(f"Profile index must be in 0..{info['profile_count'] - 1}")

        if args.clear_overrides:
            ok1 = dev.set_travel(prof_idx, mode_id, act_u, rt_p_u, rt_r_u, entire=True)
            ok2 = dev.set_travel(prof_idx, 0, 0, 0, 0, entire=False, row_masks=ANSI84_MASK)
            if not (ok1 and ok2):
                raise RuntimeError(f"Write failed (global={ok1}, clear_overrides={ok2})")
            desc = f"Profile {prof_idx}: set global to {MODE_NAMES[mode_id]} {act_u/10:.1f}mm (RT {rt_p_u/10:.1f}/{rt_r_u/10:.1f}mm) and cleared all 84 per-key overrides"
        elif args.global_only:
            if mode_id == 0:
                raise ValueError("--global cannot use mode 'global'")
            ok = dev.set_travel(prof_idx, mode_id, act_u, rt_p_u, rt_r_u, entire=True)
            if not ok:
                raise RuntimeError("Failed to write global travel config")
            desc = f"Profile {prof_idx}: set global to {MODE_NAMES[mode_id]} {act_u/10:.1f}mm"
        elif args.keys:
            rcs = parse_key_list(args.keys)
            masks = [0] * MATRIX_ROWS
            for r, c in rcs:
                masks[r] |= 1 << c
            ok = dev.set_travel(prof_idx, mode_id, act_u, rt_p_u, rt_r_u, entire=False, row_masks=masks)
            if not ok:
                raise RuntimeError("Failed to write per-key travel config")
            desc = f"Profile {prof_idx}: set {len(rcs)} keys ({','.join(KEY_NAMES[rc] for rc in rcs)}) to {MODE_NAMES[mode_id]} {act_u/10:.1f}mm"
        else:
            ok = dev.set_travel(prof_idx, mode_id, act_u, rt_p_u, rt_r_u, entire=False, row_masks=ANSI84_MASK)
            if not ok:
                raise RuntimeError("Failed to write all-key travel config")
            desc = f"Profile {prof_idx}: set all 84 keys to {MODE_NAMES[mode_id]} {act_u/10:.1f}mm"

        saved = False
        if not args.no_save:
            saved = dev.save_profile(prof_idx)
            if not saved:
                raise RuntimeError("AMC_SAVE_PROFILE persistence failed")

        raw = dev.get_profile_raw(prof_idx, info["profile_size"])
        p = decode_profile(raw)
        g = p["global"]
        print(f"[OK] {desc} | EEPROM saved={saved}")
        print(
            f"Verified -> Profile {prof_idx}: Global=({MODE_NAMES.get(g['mode'])}, act={g['act_pt']/10:.1f}mm, "
            f"RT={g['rt_press']/10:.1f}/{g['rt_release']/10:.1f}mm), per-key overrides={len(p['overrides'])}"
        )


def cmd_select_profile(args):
    with _open_device(args) as dev:
        if not dev.select_profile(args.profile):
            raise RuntimeError(f"Failed to select Profile {args.profile}")
        info = dev.get_info()
        print(f"[OK] Active profile is now #{info['current_profile']}")


def cmd_reset_profile(args):
    with _open_device(args) as dev:
        if not dev.reset_profile(args.profile):
            raise RuntimeError(f"Failed to reset Profile {args.profile}")
        info = dev.get_info()
        p = decode_profile(dev.get_profile_raw(args.profile, info["profile_size"]))
        g = p["global"]
        print(
            f"[OK] Profile {args.profile} reset to factory defaults -> Global=({MODE_NAMES.get(g['mode'])}, "
            f"act={g['act_pt']/10:.1f}mm), overrides={len(p['overrides'])}"
        )


def cmd_calibrate(args):
    with _open_device(args) as dev:
        keys = dev.read_all_keys(include_calib=False)
        over = [k for k in keys if k["live_val"] >= 3450]
        if over and not args.force:
            print("[ABORT] Keys below have idle ADC near/above 3500; calibration in strong magnetic fields produces skewed baselines:")
            print("  " + ", ".join(f"{k['key']}={k['live_val']}" for k in over))
            print("Move keyboard to a clean desk until all keys are < 3400, or pass --force to proceed anyway.")
            sys.exit(2)

        if not args.yes:
            print("Starting interactive 84-key full-travel calibration.")
            print("Steps: 1) Hands off keyboard, press Enter to sample zero-travel; 2) Press all 84 keys fully down until LEDs turn green; 3) Auto-saves 3s after completion (or Ctrl+C to save & exit).")
            input("Confirm hands are off the keyboard, then press Enter...")

        if not dev.set_calibrate(CALIB_ZERO_TRAVEL_MANUAL):
            raise RuntimeError("Failed to enter manual calibration mode")

        time.sleep(0.15)
        st = dev.get_calibrate_state()
        print(f"Zero-travel sampled (cali_state={st['cali_state']}; 3=waiting for full-travel presses). Press each of the 84 keys all the way down...")

        total = sum(bin(m).count("1") for m in ANSI84_MASK)
        last_done_cnt = -1
        try:
            while True:
                st = dev.get_calibrate_state()
                if not st:
                    time.sleep(0.15)
                    continue
                if st["cali_state"] == 0:
                    print("\n[OK] All 84 keys calibrated and saved to EEPROM!")
                    break
                done_keys = []
                todo_keys = []
                for r in range(MATRIX_ROWS):
                    for c in range(MATRIX_COLS):
                        if not (ANSI84_MASK[r] & (1 << c)):
                            continue
                        if st["done_mask"][r] & (1 << c):
                            done_keys.append(KEY_NAMES[(r, c)])
                        else:
                            todo_keys.append(KEY_NAMES[(r, c)])
                if len(done_keys) != last_done_cnt:
                    last_done_cnt = len(done_keys)
                    rem_preview = " ".join(todo_keys[:16]) + (f" ...(+{len(todo_keys)-16})" if len(todo_keys) > 16 else "")
                    print(f"Progress: {len(done_keys):2d}/{total} | Remaining ({len(todo_keys):2d}): {rem_preview}", flush=True)
                time.sleep(0.15)
        except KeyboardInterrupt:
            print("\nInterrupted; sending save-and-exit command...")
            dev.set_calibrate(CALIB_SAVE_AND_EXIT)
            time.sleep(0.2)

        time.sleep(0.2)
        after = dev.read_all_keys(include_calib=True)
        phantom = [k for k in after if k["travel_01mm"] > 0 or k["pressed"]]
        ranges = [k["saved_zero"] - k["saved_full"] for k in after]
        print(f"Post-calibration check -> Saved Range: min={min(ranges)}, max={max(ranges)} | Idle phantom keys: {len(phantom)}")
        if phantom:
            print("  Phantom keys: " + ", ".join(f"{k['key']}={k['travel_01mm']/10:.1f}mm" for k in phantom))


# --- Guarded firmware verification, build, and DFU flash ---

def _resolve_qmk_repo(arg_repo):
    if arg_repo:
        return Path(arg_repo).expanduser().resolve()
    env_repo = os.environ.get("KEYCHRON_QMK_REPO")
    if env_repo:
        return Path(env_repo).expanduser().resolve()
    cwd = Path.cwd()
    if (cwd / "keyboards" / "keychron").is_dir():
        return cwd
    raise RuntimeError(
        "QMK repository path not specified. Pass --qmk-repo <path>, set KEYCHRON_QMK_REPO, "
        "or run from inside your qmk_firmware checkout."
    )


def _resolve_arm_toolchain_bin(arg_toolchain=None):
    if arg_toolchain:
        p = Path(arg_toolchain).expanduser().resolve()
        if not (p / "arm-none-eabi-gcc").is_file():
            raise RuntimeError(f"arm-none-eabi-gcc not found in {p}")
        return p
    env_tc = os.environ.get("KEYCHRON_ARM_TOOLCHAIN_BIN")
    if env_tc:
        p = Path(env_tc).expanduser().resolve()
        if (p / "arm-none-eabi-gcc").is_file():
            return p
    gcc = shutil.which("arm-none-eabi-gcc")
    if gcc:
        return Path(gcc).resolve().parent
    return None


def parse_hex_start(hex_path: Path):
    """Return (base_addr, first_data_bytes) from an Intel HEX file."""
    upper = 0
    for line in hex_path.read_text(encoding="ascii").splitlines():
        line = line.strip()
        if not line.startswith(":"):
            continue
        byte_count = int(line[1:3], 16)
        addr = int(line[3:7], 16)
        rec_type = int(line[7:9], 16)
        data = bytes.fromhex(line[9 : 9 + byte_count * 2])
        if rec_type == 0x04 and byte_count == 2:
            upper = struct.unpack(">H", data)[0] << 16
        elif rec_type == 0x00 and byte_count > 0:
            return upper + addr, data
    raise RuntimeError(f"Could not parse initial data record from Intel HEX: {hex_path}")


def verify_firmware_image(bin_path: Path, qmk_repo: Path = None, fw_basename: str = DEFAULT_FW_BASENAME, toolchain_bin: Path = None):
    """Hard safety gate for STM32F401xC K2 HE binaries before DFU flashing.

    Validates Cortex-M4 vector table (SP & Reset_Handler), flash size bounds,
    DFU suffix, and cross-checks sibling .hex/.elf start addresses so an offset
    flash address can never brick the application image.
    """
    if not bin_path.is_file():
        raise RuntimeError(f"Firmware binary not found: {bin_path}")

    raw = bin_path.read_bytes()
    size = len(raw)
    if size < 64 * 1024 or size > STM32_FLASH_SIZE + 64:
        raise RuntimeError(f"Unexpected firmware size: {size} bytes (expected 64KB..256KB)")

    # 1) Validate Cortex-M4 vector table at offset 0 -> MUST flash to 0x08000000
    sp, reset_vec = struct.unpack("<II", raw[:8])
    if not (STM32_SRAM_BASE < sp <= STM32_SRAM_BASE + STM32_SRAM_SIZE and (sp & 0x3) == 0):
        raise RuntimeError(
            f"Invalid STM32F401 initial stack pointer in BIN header (SP=0x{sp:08X}, "
            "expected aligned 0x20000004..0x20010000). Refusing to flash!"
        )
    if not (STM32_FLASH_BASE <= reset_vec < STM32_FLASH_BASE + STM32_FLASH_SIZE and (reset_vec & 0x1) == 1):
        raise RuntimeError(
            f"Invalid Cortex-M4 Reset_Handler in BIN header (0x{reset_vec:08X}, "
            "expected odd Thumb address in 0x08000000..0x0803FFFF). Refusing to flash!"
        )

    # 2) Check optional QMK DFU suffix (16 bytes at EOF: ..., 'U','F','D', len=16, crc32)
    dfu_suffix_ok = False
    if size >= 16 and raw[-8:-5] == b"UFD" and raw[-5] == 16:
        suf_pid, suf_vid = struct.unpack("<HH", raw[-14:-10])
        if suf_vid != 0x0483 or suf_pid != 0xDF11:
            raise RuntimeError(f"DFU suffix VID:PID mismatch (0x{suf_vid:04X}:0x{suf_pid:04X} != 0483:DF11). Refusing to flash!")
        dfu_suffix_ok = True

    # 3) Cross-check sibling .hex and .elf in .build/ when present
    hex_checked = False
    elf_checked = False
    if qmk_repo is not None:
        build_dir = qmk_repo / ".build"
        hex_path = build_dir / f"{fw_basename}.hex"
        elf_path = build_dir / f"{fw_basename}.elf"

        if hex_path.is_file():
            hex_addr, hex_head = parse_hex_start(hex_path)
            if hex_addr != STM32_FLASH_BASE:
                raise RuntimeError(
                    f"HEX start address 0x{hex_addr:08X} != locked flash base 0x{STM32_FLASH_BASE:08X}. Refusing to flash!"
                )
            if raw[: len(hex_head)] != hex_head:
                raise RuntimeError(
                    f"BIN header disagrees with .build/{hex_path.name} (stale artifact). Re-run build-fw!"
                )
            hex_checked = True

        if elf_path.is_file():
            if bin_path.stat().st_mtime + 2.0 < elf_path.stat().st_mtime:
                raise RuntimeError(f"BIN is older than .build/{elf_path.name}. Re-run build-fw!")
            objdump = None
            if toolchain_bin and (toolchain_bin / "arm-none-eabi-objdump").is_file():
                objdump = str(toolchain_bin / "arm-none-eabi-objdump")
            else:
                objdump = shutil.which("arm-none-eabi-objdump")
            if objdump:
                out = subprocess.check_output([objdump, "-h", str(elf_path)], text=True)
                m = re.search(r"\.vectors\s+([0-9a-fA-F]+)\s+([0-9a-fA-F]+)", out)
                if not m:
                    raise RuntimeError("No .vectors section found in ELF. Refusing to flash!")
                vec_vma = int(m.group(2), 16)
                if vec_vma != STM32_FLASH_BASE:
                    raise RuntimeError(
                        f"ELF .vectors VMA=0x{vec_vma:08X} != 0x{STM32_FLASH_BASE:08X}. Refusing to flash!"
                    )
                elf_checked = True

    return {
        "bin_path": str(bin_path),
        "size": size,
        "flash_addr": STM32_FLASH_BASE,
        "sp": sp,
        "reset_vec": reset_vec,
        "dfu_suffix_ok": dfu_suffix_ok,
        "hex_checked": hex_checked,
        "elf_checked": elf_checked,
    }


def _print_fw_verify(meta):
    print("[OK] Firmware image safety checks passed:")
    print(f"  File       : {meta['bin_path']} ({meta['size']} bytes)")
    print(f"  Flash Base : 0x{meta['flash_addr']:08X} (locked to STM32F401 .vectors)")
    print(f"  Vectors    : SP=0x{meta['sp']:08X}, Reset_Handler=0x{meta['reset_vec']:08X}")
    print(f"  CrossCheck : dfu_suffix={meta['dfu_suffix_ok']}, hex={meta['hex_checked']}, elf={meta['elf_checked']}")


def cmd_verify_fw(args):
    qmk_repo = None
    if args.qmk_repo or os.environ.get("KEYCHRON_QMK_REPO") or (Path.cwd() / "keyboards" / "keychron").is_dir():
        qmk_repo = _resolve_qmk_repo(args.qmk_repo)
    if args.bin:
        bin_path = Path(args.bin).expanduser().resolve()
    elif qmk_repo is not None:
        bin_path = qmk_repo / f"{args.fw_basename}.bin"
    else:
        raise RuntimeError("Specify --bin <file.bin> or --qmk-repo <qmk_firmware_dir>.")
    tc = _resolve_arm_toolchain_bin(args.toolchain_bin)
    meta = verify_firmware_image(bin_path, qmk_repo=qmk_repo, fw_basename=args.fw_basename, toolchain_bin=tc)
    _print_fw_verify(meta)


def cmd_build_fw(args):
    qmk_repo = _resolve_qmk_repo(args.qmk_repo)
    tc = _resolve_arm_toolchain_bin(args.toolchain_bin)
    if not tc:
        raise RuntimeError(
            "arm-none-eabi-gcc not found. Install Arm GNU Toolchain (with newlib headers) "
            "and add it to PATH or pass --toolchain-bin / set KEYCHRON_ARM_TOOLCHAIN_BIN."
        )
    env = os.environ.copy()
    env["PATH"] = f"{tc}:{env.get('PATH', '')}"

    # Quick sanity check that the toolchain includes newlib stdint.h (catches --without-headers builds)
    probe = subprocess.run(
        [str(tc / "arm-none-eabi-gcc"), "-E", "-x", "c", "-"],
        input="#include <stdint.h>\n",
        text=True,
        capture_output=True,
        env=env,
    )
    if probe.returncode != 0:
        raise RuntimeError(
            f"Toolchain at {tc} cannot compile '#include <stdint.h>' (likely built --without-headers). "
            "Point --toolchain-bin or KEYCHRON_ARM_TOOLCHAIN_BIN to an official Arm GNU Toolchain."
        )

    cmd = ["make", args.target]
    print(f"Building {args.target} using {tc} ...")
    subprocess.run(cmd, cwd=str(qmk_repo), env=env, check=True)
    bin_path = qmk_repo / f"{args.fw_basename}.bin"
    meta = verify_firmware_image(bin_path, qmk_repo=qmk_repo, fw_basename=args.fw_basename, toolchain_bin=tc)
    _print_fw_verify(meta)


def cmd_flash_fw(args):
    qmk_repo = None
    if args.qmk_repo or os.environ.get("KEYCHRON_QMK_REPO") or (Path.cwd() / "keyboards" / "keychron").is_dir():
        qmk_repo = _resolve_qmk_repo(args.qmk_repo)
    if args.bin:
        bin_path = Path(args.bin).expanduser().resolve()
    elif qmk_repo is not None:
        bin_path = qmk_repo / f"{args.fw_basename}.bin"
    else:
        raise RuntimeError("Specify --bin <file.bin> or --qmk-repo <qmk_firmware_dir>.")
    tc = _resolve_arm_toolchain_bin(args.toolchain_bin)

    # 1) Hard firmware image verification (cannot be bypassed)
    meta = verify_firmware_image(bin_path, qmk_repo=qmk_repo, fw_basename=args.fw_basename, toolchain_bin=tc)
    _print_fw_verify(meta)

    dfu_util = shutil.which("dfu-util")
    if not dfu_util:
        raise RuntimeError("dfu-util not found. Install it first (e.g. `brew install dfu-util`).")

    # 2) Verify DFU device is attached and alt=0 Internal Flash starts at 0x08000000
    dfu_list = subprocess.check_output([dfu_util, "-l"], text=True, stderr=subprocess.STDOUT)
    if STM32_DFU_VID_PID not in dfu_list.lower():
        raise RuntimeError(
            f"No STM32 DFU device ({STM32_DFU_VID_PID}) detected.\n"
            "Switch keyboard to Cable mode, unplug USB, hold Esc (or the PCB Reset button under Spacebar), "
            "plug USB back in, and retry."
        )
    expected_flash_sig = f"/0x{STM32_FLASH_BASE:08x}/"
    if expected_flash_sig not in dfu_list.lower():
        raise RuntimeError(
            f"DFU alt=0 layout does not contain {expected_flash_sig}. Refusing to flash wrong target!\n{dfu_list}"
        )

    # 3) Flash strictly to verified base address 0x08000000:leave (never manually typed)
    flash_cmd = [
        dfu_util,
        "-a", "0",
        "-d", STM32_DFU_VID_PID,
        "-s", f"0x{STM32_FLASH_BASE:08X}:leave",
        "-D", str(bin_path),
    ]
    print("Flashing with guarded DFU command: " + " ".join(flash_cmd))
    subprocess.run(flash_cmd, check=True)

    # 4) Post-flash live boot verification
    print("Waiting for keyboard to reboot and enumerate USB Raw HID...")
    deadline = time.time() + 10.0
    booted_info = None
    while time.time() < deadline:
        time.sleep(0.5)
        try:
            with _open_device(args) as dev:
                booted_info = dev.get_info()
                break
        except Exception:
            continue

    if not booted_info:
        raise RuntimeError("Flash succeeded, but keyboard did not enumerate over USB Raw HID within 10s.")

    print(
        f"[OK] Keyboard booted cleanly! Firmware: {booted_info['firmware_version']} "
        f"(proto={booted_info['protocol_version']}, analog_v={booted_info['analog_matrix_version']})"
    )
    print("Note: Flashing from 0x08000000 erases emulated EEPROM (profile actuation resets to 2.0mm). Restore custom profiles with `set-actuation` if needed.")


def _parse_hex_or_int(val):
    return int(val, 0)


def build_parser():
    p = argparse.ArgumentParser(
        prog="keychron-he-cli",
        description="Zero-dependency macOS USB Raw HID diagnostic, calibration, actuation, and guarded DFU flash CLI for Keychron Hall Effect keyboards (K2 HE).",
    )
    p.add_argument("--vid", type=_parse_hex_or_int, default=DEFAULT_VID, help=f"USB Vendor ID (default: 0x{DEFAULT_VID:04X})")
    p.add_argument("--pid", type=_parse_hex_or_int, default=DEFAULT_PID, help=f"USB Product ID (default: 0x{DEFAULT_PID:04X})")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Read-only device info, active profile, and magnetic health alerts").set_defaults(func=cmd_status)

    hm = sub.add_parser("heatmap", help="Read-only 2D 84-key live ADC & drift heatmap")
    hm.add_argument("--calib", action="store_true", help="Also print full 84-key RAM & EEPROM calibration table")
    hm.set_defaults(func=cmd_heatmap)

    sub.add_parser("profiles", help="Read-only decode of all 3 onboard profiles").set_defaults(func=cmd_profiles)

    w = sub.add_parser("watch", help="Live-stream key ADC values and travel (for diagnosing magnetic interference)")
    w.add_argument("--keys", help="Comma-separated key names, e.g. LSHFT,LCTL,END,UP,RGHT")
    w.add_argument("--all", action="store_true", help="Watch all 84 keys")
    w.add_argument("--interval", type=float, default=0.3, help="Polling interval in seconds (default: 0.3)")
    w.add_argument("--count", type=int, default=0, help="Number of samples (0 = continuous)")
    w.set_defaults(func=cmd_watch)

    bk = sub.add_parser("backup", help="Read-only JSON backup of all profiles and 84-key calibration data")
    bk.add_argument("output", help="Output JSON path")
    bk.set_defaults(func=cmd_backup)

    sa = sub.add_parser("set-actuation", help="Configure actuation mode and travel distance (writes to keyboard)")
    sa.add_argument("--profile", type=int, default=None, help="Target profile index 0/1/2 (default: active)")
    sa.add_argument("--mode", required=True, choices=["regular", "static", "rapid", "rt", "global"], help="Actuation mode")
    sa.add_argument("--act", type=float, default=2.0, help="Actuation point in mm (0.2..3.8, default: 2.0)")
    sa.add_argument("--rt-press", type=float, default=0.4, help="Rapid Trigger press sensitivity in mm (default: 0.4)")
    sa.add_argument("--rt-release", type=float, default=0.4, help="Rapid Trigger release sensitivity in mm (default: 0.4)")
    scope = sa.add_mutually_exclusive_group()
    scope.add_argument("--clear-overrides", action="store_true", help="Set global config and clear all 84 per-key overrides (recommended)")
    scope.add_argument("--global", dest="global_only", action="store_true", help="Update global config only (keep existing per-key overrides)")
    scope.add_argument("--all-keys", action="store_true", help="Write explicit per-key overrides to all 84 keys")
    scope.add_argument("--keys", help="Update specific keys only (comma-separated, e.g. LSHFT,LCTL,RGHT)")
    sa.add_argument("--no-save", action="store_true", help="Write to RAM only without persisting to EEPROM")
    sa.set_defaults(func=cmd_set_actuation)

    sp = sub.add_parser("select-profile", help="Switch active profile (0/1/2)")
    sp.add_argument("profile", type=int, choices=[0, 1, 2])
    sp.set_defaults(func=cmd_select_profile)

    rp = sub.add_parser("reset-profile", help="Reset a profile to factory defaults")
    rp.add_argument("profile", type=int, choices=[0, 1, 2])
    rp.set_defaults(func=cmd_reset_profile)

    cal = sub.add_parser("calibrate", help="Interactive terminal 84-key full-travel calibration")
    cal.add_argument("--yes", action="store_true", help="Skip Enter prompt and sample zero-travel immediately")
    cal.add_argument("--force", action="store_true", help="Proceed even if idle keys are >= 3450 ADC")
    cal.set_defaults(func=cmd_calibrate)

    vfw = sub.add_parser("verify-fw", help="Verify STM32F401 firmware vector table, size, DFU suffix, and HEX/ELF base address")
    vfw.add_argument("--qmk-repo", default=None, help="Path to qmk_firmware checkout (or set KEYCHRON_QMK_REPO)")
    vfw.add_argument("--bin", default=None, help="Path to firmware .bin (default: <qmk-repo>/<fw-basename>.bin)")
    vfw.add_argument("--fw-basename", default=DEFAULT_FW_BASENAME, help=f"Firmware artifact basename (default: {DEFAULT_FW_BASENAME})")
    vfw.add_argument("--toolchain-bin", default=None, help="Path to Arm GNU Toolchain bin/ (or set KEYCHRON_ARM_TOOLCHAIN_BIN)")
    vfw.set_defaults(func=cmd_verify_fw)

    bfw = sub.add_parser("build-fw", help="Build QMK firmware with validated Arm GNU Toolchain and run verify-fw")
    bfw.add_argument("--qmk-repo", default=None, help="Path to qmk_firmware checkout (or set KEYCHRON_QMK_REPO)")
    bfw.add_argument("--target", default=DEFAULT_QMK_TARGET, help=f"QMK make target (default: {DEFAULT_QMK_TARGET})")
    bfw.add_argument("--fw-basename", default=DEFAULT_FW_BASENAME, help=f"Firmware artifact basename (default: {DEFAULT_FW_BASENAME})")
    bfw.add_argument("--toolchain-bin", default=None, help="Path to Arm GNU Toolchain bin/ (or set KEYCHRON_ARM_TOOLCHAIN_BIN)")
    bfw.set_defaults(func=cmd_build_fw)

    ffw = sub.add_parser("flash-fw", help="Safety-gated DFU flash locked to 0x08000000 with post-flash boot verification")
    ffw.add_argument("--qmk-repo", default=None, help="Path to qmk_firmware checkout (or set KEYCHRON_QMK_REPO)")
    ffw.add_argument("--bin", default=None, help="Path to firmware .bin (default: <qmk-repo>/<fw-basename>.bin)")
    ffw.add_argument("--fw-basename", default=DEFAULT_FW_BASENAME, help=f"Firmware artifact basename (default: {DEFAULT_FW_BASENAME})")
    ffw.add_argument("--toolchain-bin", default=None, help="Path to Arm GNU Toolchain bin/ (or set KEYCHRON_ARM_TOOLCHAIN_BIN)")
    ffw.set_defaults(func=cmd_flash_fw)

    return p


def main():
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.func(args)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
