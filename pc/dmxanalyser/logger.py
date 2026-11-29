"""Long-term logging: stream everything to disk safely for hours or days.

- Same .dmxlog record format as a normal recording, so logs open in Analysis and
  play back in Emulation.
- Flushed every second and fsynced every few seconds; a crash or power cut loses at
  most a few seconds, and a cut-off last record is ignored when reading.
- Splits into parts (every N minutes or M MB) in one folder.
- Optional "changes and faults only" mode keeps files small for multi-day runs.
- Writes events.csv (problems as they happen) and stats.csv (one line a minute).
"""
from __future__ import annotations

import csv
import datetime as dt
import os
import shutil
import struct
import threading
import time

from . import protocol as P
from .sources import LOG_MAGIC

KEEPALIVE_S = 1.0          # in changes-only mode, still store one packet a second
FSYNC_S = 5.0
MIN_FREE_BYTES = 1_000_000_000


class LongLogger:
    def __init__(self, folder: str, split_minutes: int = 60, split_mb: int = 500,
                 changes_only: bool = False, name: str | None = None):
        os.makedirs(folder, exist_ok=True)
        self.folder = folder
        self.split_s = max(1, split_minutes) * 60
        self.split_bytes = max(1, split_mb) * 1_000_000
        self.changes_only = changes_only
        self.base = name or dt.datetime.now().strftime("dmx_%Y%m%d_%H%M%S")
        self.lock = threading.Lock()
        self.part = 0
        self.f = None
        self.started = time.time()
        self.total_bytes = 0
        self.frames = 0
        self.skipped = 0
        self.error: str | None = None
        self.stopped_reason: str | None = None
        self._last_pkt: dict[int, tuple] = {}      # start code -> (data, flags, time)
        self._last_flush = self._last_sync = time.time()
        self._open_part()
        self.events_path = os.path.join(folder, f"{self.base}_events.csv")
        self.stats_path = os.path.join(folder, f"{self.base}_stats.csv")
        self._ev_f = open(self.events_path, "a", newline="", encoding="utf-8")
        self._ev = csv.writer(self._ev_f)
        self._ev.writerow(["time", "severity", "problem", "details", "count_total"])
        self._st_f = open(self.stats_path, "a", newline="", encoding="utf-8")
        self._st = csv.writer(self._st_f)
        self._st.writerow(["time", "packets", "packets_per_s", "refresh_hz_avg", "slots",
                           "errors", "warnings", "dropped", "logged_MB"])
        self._issue_seen: dict[str, tuple] = {}    # key -> (count logged, time logged)
        self._last_stats = time.time()
        self._last_packets = 0

    # ------------------------------------------------------------ files
    @property
    def path(self) -> str:
        return os.path.join(self.folder, f"{self.base}_part{self.part:03d}.dmxlog")

    def _open_part(self):
        if self.f:
            self._close_file()
        self.part += 1
        self.f = open(self.path, "wb")
        self.f.write(LOG_MAGIC)
        self.part_started = time.time()
        self.part_bytes = len(LOG_MAGIC)
        self.total_bytes += len(LOG_MAGIC)

    def _close_file(self):
        try:
            self.f.flush()
            os.fsync(self.f.fileno())
        except OSError:
            pass
        self.f.close()
        self.f = None

    # ------------------------------------------------------------ data (any thread)
    def _keep(self, now: float, typ: int, payload: bytes) -> bool:
        if not self.changes_only or typ != P.MSG_PACKET or len(payload) < P.Packet.HDR_LEN:
            return True
        hdr = struct.unpack_from(P.Packet.HDR, payload)
        flags, brk, mab, bit_ps = hdr[14], hdr[2], hdr[3], hdr[8]
        data = payload[P.Packet.HDR_LEN:]
        sc = data[0] if data else -1
        bad = flags & ~(P.F_RDM_CS_OK | P.F_END_RDM_LEN | P.F_END_IDLE) & 0xFFFF
        off_spec = brk and (brk < 92_000 or mab < 12_000) or (bit_ps and not
                                                              3_920_000 <= bit_ps <= 4_080_000)
        last = self._last_pkt.get(sc)
        if bad or off_spec or sc != 0 or last is None or last[0] != data or \
                now - last[2] >= KEEPALIVE_S:
            self._last_pkt[sc] = (data, flags, now)
            return True
        return False

    def write(self, now: float, typ: int, payload: bytes):
        with self.lock:
            if self.f is None:
                return
            if not self._keep(now, typ, payload):
                self.skipped += 1
                return
            rec = struct.pack("<dBH", now, typ, len(payload)) + payload
            try:
                self.f.write(rec)
                self.frames += 1
                self.part_bytes += len(rec)
                self.total_bytes += len(rec)
                if now - self._last_flush >= 1.0:
                    self.f.flush()
                    self._last_flush = now
                if now - self._last_sync >= FSYNC_S:
                    os.fsync(self.f.fileno())
                    self._last_sync = now
                if self.part_bytes >= self.split_bytes or now - self.part_started >= self.split_s:
                    self._open_part()
            except OSError as e:
                self.error = str(e)
                self.stopped_reason = f"Disk write failed: {e}"
                try:
                    self.f.close()
                except OSError:
                    pass
                self.f = None

    # ------------------------------------------------------------ UI thread
    def periodic(self, an, now: float | None = None):
        """Call about once a second from the UI: events.csv, stats.csv, disk space."""
        now = now or time.time()
        stamp = dt.datetime.fromtimestamp(now).isoformat(timespec="seconds")
        for it in an.issues.values():
            seen = self._issue_seen.get(it.key)
            if seen is None or (it.count > seen[0] and now - seen[1] >= 60):
                self._ev.writerow([stamp, it.severity, it.title, it.detail, it.count])
                self._issue_seen[it.key] = (it.count, now)
        self._ev_f.flush()
        if now - self._last_stats >= 60:
            S = an.stats
            pk = an.total_packets - self._last_packets
            errors = sum(1 for i in an.issues.values() if i.severity == "error")
            warns = sum(1 for i in an.issues.values() if i.severity == "warning")
            self._st.writerow([stamp, an.total_packets, f"{pk / (now - self._last_stats):.1f}",
                               f"{S['rate'].avg:.2f}" if S["rate"].n else "",
                               an.dmx_slots, errors, warns,
                               an.status.dropped if an.status else 0,
                               f"{self.total_bytes / 1e6:.1f}"])
            self._st_f.flush()
            self._last_stats = now
            self._last_packets = an.total_packets
        try:
            if shutil.disk_usage(self.folder).free < MIN_FREE_BYTES:
                self.stopped_reason = "Stopped: less than 1 GB free on the disk"
                self.close()
        except OSError:
            pass

    def close(self):
        with self.lock:
            if self.f:
                self._close_file()
        for f in (self._ev_f, self._st_f):
            try:
                f.close()
            except (OSError, ValueError):
                pass

    @property
    def active(self) -> bool:
        return self.f is not None

    def summary(self) -> str:
        el = int(time.time() - self.started)
        h, m = divmod(el // 60, 60)
        return f"● LOG {h}h{m:02d}m  {self.total_bytes / 1e6:,.1f} MB  part {self.part}"
