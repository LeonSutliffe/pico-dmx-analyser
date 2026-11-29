"""One-click firmware update: the app carries the matching firmware (DMXAnalyser.uf2), reboots the
analyser into its USB bootloader, copies the file to the drive that appears, and reconnects."""
from __future__ import annotations

import glob
import os
import string
import sys

UF2_NAME = "DMXAnalyser.uf2"
UF2_MAGIC0, UF2_MAGIC1 = 0x0A324655, 0x9E5D5157
RP2350_FAMILIES = {0xE48BFF59, 0xE48BFF5A, 0xE48BFF5B, 0xE48BFF57, 0xE48BFF58}  # RP2350 ARM/RISC-V/abs
RP2040_FAMILY = 0xE48BFF56


def _bundle_dirs():
    here = os.path.dirname(os.path.abspath(__file__))
    dirs = []
    if hasattr(sys, "_MEIPASS"):
        dirs.append(os.path.join(sys._MEIPASS, "firmware"))
    dirs.append(os.path.join(here, "firmware"))
    return dirs


def parse_version(text: str):
    try:
        parts = tuple(int(x) for x in text.strip().split(".")[:3])
        return parts + (0,) * (3 - len(parts))
    except ValueError:
        return None


def bundled():
    """(uf2_path, (major, minor, patch)) for the firmware packed into the app, or None."""
    for d in _bundle_dirs():
        uf2 = os.path.join(d, UF2_NAME)
        if os.path.isfile(uf2):
            ver = None
            vf = os.path.join(d, "firmware-version.txt")
            if os.path.isfile(vf):
                with open(vf, encoding="utf-8") as f:
                    ver = parse_version(f.read())
            return uf2, ver
    return None


def check_uf2(path: str) -> str | None:
    """None if the file looks like an RP2350 UF2, else a reason it doesn't."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        return str(e)
    if len(data) < 512 or len(data) % 512:
        return "not a UF2 file (wrong size)"
    import struct
    fams = set()
    for off in range(0, min(len(data), 512 * 64), 512):
        m0, m1, flags, _addr, _n, _bno, _nb, fam = struct.unpack_from("<8I", data, off)
        if (m0, m1) != (UF2_MAGIC0, UF2_MAGIC1):
            return "not a UF2 file (bad block header)"
        if flags & 0x2000:
            fams.add(fam)
    if fams and fams <= {RP2040_FAMILY}:
        return "this UF2 is built for the RP2040 (original Pico), not the RP2350"
    return None


def _drive_ok(root: str) -> bool:
    info = os.path.join(root, "INFO_UF2.TXT")
    try:
        with open(info, encoding="ascii", errors="replace") as f:
            txt = f.read()
    except OSError:
        return False
    return "RP2" in txt or "RPI" in txt.upper()


def bootsel_drives() -> list[str]:
    """Mounted Pico bootloader drives (the 'RP2350' USB stick that appears in BOOTSEL mode)."""
    if os.name == "nt":
        cands = [f"{c}:\\" for c in string.ascii_uppercase[3:]]
    else:
        cands = (glob.glob("/media/*/*") + glob.glob("/run/media/*/*") + glob.glob("/media/*")
                 + glob.glob("/Volumes/*"))
    out = []
    for root in cands:
        try:
            if os.path.isdir(root) and _drive_ok(root):
                out.append(root)
        except OSError:
            continue
    return out


def copy_uf2(src: str, drive: str, progress=None) -> None:
    """Copy the UF2 onto the bootloader drive. The Pico reboots as soon as the last block lands,
    so an error on close after every byte was written still counts as success."""
    size = os.path.getsize(src)
    dst = os.path.join(drive, UF2_NAME)
    written = 0
    try:
        with open(src, "rb") as fi, open(dst, "wb") as fo:
            while True:
                chunk = fi.read(64 * 1024)
                if not chunk:
                    break
                fo.write(chunk)
                written += len(chunk)
                if progress:
                    progress(written / size)
            fo.flush()
            try:
                os.fsync(fo.fileno())
            except OSError:
                pass
    except OSError:
        if written < size:
            raise


def fmt(ver) -> str:
    return ".".join(map(str, ver)) if ver else "unknown"
