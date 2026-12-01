"""Data sources: the real USB device, the simulator, and recorded log files.

Each source runs a background thread that turns bytes into decoded messages and
puts (pc_time, msg) into a queue the UI drains on a timer.
"""
from __future__ import annotations

import queue
import struct
import threading
import time

from . import protocol as P
from .simulator import Simulator

LOG_MAGIC = b"DMXALOG1\n"
PICO_VID = 0x2E8A


def list_ports():
    """Return [(device, description, is_pico)], Picos first."""
    try:
        from serial.tools import list_ports as lp
    except ImportError:
        return []
    out = []
    for p in lp.comports():
        is_pico = p.vid == PICO_VID
        desc = p.description or p.device
        out.append((p.device, desc, is_pico))
    out.sort(key=lambda x: (not x[2], x[0]))
    return out


class Recorder:
    """Writes every received frame to a .dmxlog file."""

    def __init__(self, path: str):
        self.path = path
        self.f = open(path, "wb")
        self.f.write(LOG_MAGIC)
        self.lock = threading.Lock()
        self.frames = 0
        self.bytes = len(LOG_MAGIC)

    def write(self, pc_time: float, typ: int, payload: bytes):
        rec = struct.pack("<dBH", pc_time, typ, len(payload)) + payload
        with self.lock:
            if self.f:
                self.f.write(rec)
                self.frames += 1
                self.bytes += len(rec)

    def close(self):
        with self.lock:
            if self.f:
                self.f.close()
                self.f = None


def read_log(path: str):
    """Yield (pc_time, msg) from a .dmxlog file."""
    with open(path, "rb") as f:
        if f.read(len(LOG_MAGIC)) != LOG_MAGIC:
            raise ValueError("Not a DMX analyser log file")
        while True:
            hdr = f.read(11)
            if len(hdr) < 11:
                return
            t, typ, n = struct.unpack("<dBH", hdr)
            payload = f.read(n)
            if len(payload) < n:
                return
            try:
                msg = P.decode_message(typ, payload)
            except (struct.error, ValueError):
                continue
            if msg is not None:
                yield t, msg


class Source:
    name = "source"

    def __init__(self):
        self.q: queue.Queue = queue.Queue(maxsize=200000)
        self.recorder: Recorder | None = None
        self.decoder = P.FrameDecoder()
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.error: str | None = None
        self.alive = False
        self.bad_frames = 0
        self.started = time.time()
        self.last_rx: float | None = None   # PC time of the last good frame

    def start(self):
        self.alive = True
        self.started = time.time()
        self.thread = threading.Thread(target=self._run_wrapper, daemon=True)
        self.thread.start()

    def stop(self):
        self._stop.set()
        if self.thread:
            self.thread.join(timeout=2)
        self.alive = False

    def write(self, data: bytes):
        raise NotImplementedError

    def _run_wrapper(self):
        try:
            self._run()
        except Exception as e:  # noqa: BLE001 - report anything to the UI
            self.error = str(e)
        finally:
            self.alive = False

    def _handle_bytes(self, data: bytes):
        now = time.time()
        for typ, payload in self.decoder.feed(data):
            self.last_rx = now
            rec = self.recorder
            if rec:
                rec.write(now, typ, payload)
            try:
                msg = P.decode_message(typ, payload)
            except (struct.error, ValueError):
                self.bad_frames += 1
                continue
            if msg is not None:
                try:
                    self.q.put_nowait((now, msg))
                except queue.Full:
                    self.bad_frames += 1


class SerialSource(Source):
    def __init__(self, port: str):
        super().__init__()
        import serial
        self.port = port
        self.name = port
        self.ser = serial.Serial(port, 115200, timeout=0.05, write_timeout=0.5)
        try:
            self.ser.dtr = True   # arduino-pico Serial needs DTR to send
        except Exception:  # noqa: BLE001
            pass
        self.wlock = threading.Lock()

    def write(self, data: bytes):
        with self.wlock:
            self.ser.write(data)

    def _run(self):
        try:
            self.write(P.cmd_get_info())
            while not self._stop.is_set():
                data = self.ser.read(max(1, self.ser.in_waiting or 1))
                if data:
                    self._handle_bytes(data)
        finally:
            # Always release the handle, also when the device was unplugged
            # mid-read: Windows won't reopen a COM port that is still held.
            try:
                self.ser.close()
            except Exception:  # noqa: BLE001
                pass

    def stop(self):
        super().stop()
        try:
            self.ser.close()   # in case the reader thread is stuck
        except Exception:  # noqa: BLE001
            pass


class SimSource(Source):
    name = "Demo (simulated device)"

    def __init__(self, faults: bool = True):
        super().__init__()
        self.sim = Simulator(faults=faults)
        self.lock = threading.Lock()

    def write(self, data: bytes):
        with self.lock:
            self.sim.write(data)

    def _run(self):
        last = time.time()
        while not self._stop.is_set():
            time.sleep(0.02)
            now = time.time()
            with self.lock:
                self.sim.advance(now - last)
                data = self.sim.read()
            last = now
            self._handle_bytes(data)
