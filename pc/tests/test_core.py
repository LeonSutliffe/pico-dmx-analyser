import random

from dmxanalyser import protocol as P, rdm as R
from dmxanalyser.analysis import Analyzer
from dmxanalyser.simulator import Simulator, DEVICES


def test_cobs_roundtrip_fuzz():
    rng = random.Random(0)
    for n in list(range(0, 600, 7)) + [253, 254, 255, 508, 509, 1100]:
        for zp in (0.0, 0.3, 1.0):
            data = bytes(0 if rng.random() < zp else rng.randint(1, 255) for _ in range(n))
            enc = P.cobs_encode(data)
            assert 0 not in enc
            assert P.cobs_decode(enc) == data


def test_crc_check_value():
    assert P.crc16(b"123456789") == 0x29B1


def test_frame_decoder_resync():
    good = P.encode_message(P.Log("hello"))
    bad = bytearray(good)
    bad[2] ^= 0xFF
    dec = P.FrameDecoder()
    out = list(dec.feed(b"\x05junk\x00" + bytes(bad) + good[:3]))
    out += list(dec.feed(good[3:]))
    assert [P.decode_message(t, p).text for t, p in out] == ["hello"]
    assert dec.crc_errors + dec.cobs_errors >= 1


def test_packet_header_size():
    assert P.Packet.HDR_LEN == 52


def test_rdm_roundtrip():
    pkt = R.build_rdm(0x1234_56789ABC, 0x7A70_00000001, 5, 0x20, R.PID_DEVICE_INFO)
    m = R.parse_rdm(pkt)
    assert m.checksum_ok and m.length_ok and m.tn == 5 and m.pid == R.PID_DEVICE_INFO
    d = R.parse_dub_response(R.encode_dub_response(0x4D41_12345678))
    assert d.checksum_ok and d.uid == 0x4D41_12345678


def run_sim(seconds=30.0, faults=True):
    sim, an, dec = Simulator(faults=faults), Analyzer(), P.FrameDecoder()
    step = 0.05
    t = 0.0
    while t < seconds:
        sim.advance(step)
        t += step
        for typ, pl in dec.feed(sim.read()):
            an.feed(P.decode_message(typ, pl), t)
        an.tick(t)
    return an


def test_clean_signal_has_no_errors():
    an = run_sim(10, faults=False)
    errs = [i for i in an.sorted_issues() if i.severity == "error"]
    assert not errs, [(i.title, i.detail) for i in errs]
    assert 35 < an.stats["rate"].last < 42
    assert len(an.devices) == len(DEVICES)


def test_pause_resume_is_not_a_refresh_gap():
    """Pausing drops messages in the app; on resume the gap must not be reported."""
    def run(resume):
        sim, an, dec = Simulator(faults=False), Analyzer(), P.FrameDecoder()
        t = 0.0
        while t < 8.0:
            sim.advance(0.05)
            t += 0.05
            paused = 3.0 <= t < 6.0
            if resume and abs(t - 6.0) < 0.025:
                an.resume()
            for typ, pl in dec.feed(sim.read()):
                msg = P.decode_message(typ, pl)
                if paused and not isinstance(msg, (P.Status, P.Hello, P.Log)):
                    continue
                an.feed(msg, t)
            if not paused:
                an.tick(t)
        return an
    keys = ("refresh_slow", "dropout", "lost")
    assert any(k in run(False).issues for k in keys)   # without resume() the gap shows up
    an = run(True)
    bad = [(i.key, i.detail) for i in an.issues.values() if i.key in keys or i.severity == "error"]
    assert not bad, bad


def test_clear_does_not_report_not_decoding():
    """After Clear the firmware drops the partial packet and waits for the next break,
    so a LINE sample often arrives before the first packet. That must not be reported
    as "Signal present but not decoding" (Leon saw it on about 1 in 3 Clears)."""
    for clear_at in (2.0, 2.05, 2.1, 2.15, 2.2, 2.25):
        sim, an, dec = Simulator(faults=False), Analyzer(), P.FrameDecoder()
        t, cleared_t = 0.0, None
        while t < 5.0:
            sim.advance(0.05)
            t += 0.05
            if cleared_t is None and t >= clear_at:
                an.clear()
                cleared_t = t
            for typ, pl in dec.feed(sim.read()):
                msg = P.decode_message(typ, pl)
                # firmware resync: no packets for 150 ms after the reset
                if cleared_t is not None and t - cleared_t < 0.15 and isinstance(msg, P.Packet):
                    continue
                an.feed(msg, t)
            an.tick(t)
        assert "undecodable" not in an.issues, (clear_at, an.issues["undecodable"])
        assert an.total_packets > 50


def test_not_decoding_still_reported():
    """Line switching with no packets at all is still flagged, after the grace time."""
    sim, an, dec = Simulator(faults=False), Analyzer(), P.FrameDecoder()
    t = 0.0
    while t < 3.0:
        sim.advance(0.05)
        t += 0.05
        for typ, pl in dec.feed(sim.read()):
            msg = P.decode_message(typ, pl)
            if not isinstance(msg, P.Packet):
                an.feed(msg, t)
    assert "undecodable" in an.issues


def test_faults_detected():
    an = run_sim(30, faults=True)
    keys = set(an.issues)
    for k in ("break_short", "mab_short", "framing", "flicker", "glitch", "bitrate",
              "dropout", "rdm_collision", "rdm_late", "rdm_noresp"):
        assert k in keys, (k, sorted(keys))
    assert any(k.startswith("nack_") for k in keys)
    assert any(k.startswith("overlap_") for k in keys)
    labels = {d.label for d in an.devices.values()}
    assert {"Wash 1", "Wash 2", "Spot 1"} <= labels


def test_log_roundtrip(tmp_path):
    from dmxanalyser.sources import Recorder, read_log
    sim, dec = Simulator(), P.FrameDecoder()
    sim.advance(3.0)
    path = str(tmp_path / "x.dmxlog")
    rec = Recorder(path)
    n = 0
    for typ, pl in dec.feed(sim.read()):
        rec.write(1.0, typ, pl)
        n += 1
    rec.close()
    an = Analyzer()
    msgs = list(read_log(path))
    assert len(msgs) == n
    for t, m in msgs:
        an.feed(m, t)
    assert an.total_packets > 50


def run_gen(cfg, seconds=3.0, rdm_cfg=None):
    sim, an, dec = Simulator(faults=False, loopback=True), Analyzer(), P.FrameDecoder()
    if rdm_cfg is not None:
        sim.write(P.cmd_gen_rdm(rdm_cfg))
    sim.write(P.cmd_gen_levels(1, bytes(range(256)) * 2))
    sim.write(P.cmd_gen_config(cfg))
    t = 0.0
    while t < seconds:
        sim.advance(0.05)
        t += 0.05
        for typ, pl in dec.feed(sim.read()):
            an.feed(P.decode_message(typ, pl), t)
        an.tick(t)
    return sim, an


def test_gen_config_roundtrip():
    c = P.GenConfig(run=1, n_slots=100, fault=4, fault_every=3, fault_param=60000, count=7)
    assert len(c.encode()) == 44
    assert P.GenConfig.decode(c.encode()) == c
    r = P.RdmResponderConfig(enable=1, label="x")
    assert len(r.encode()) == 48
    assert P.RdmResponderConfig.decode(r.encode()) == r


def test_gen_clean_output():
    sim, an = run_gen(P.GenConfig(run=1, period_ns=25_000_000))
    assert not [i for i in an.sorted_issues() if i.severity == "error"]
    assert 38 < an.stats["rate"].last < 42
    assert an.dmx[1:5] == bytes([0, 1, 2, 3])
    assert an.gen_status is not None and an.gen_status.running


def test_gen_faults_detected():
    cases = {4: ("break_short", 60_000), 5: ("mab_short", 4_000), 1: ("framing", 0),
             2: ("glitch", 500), 3: ("dropout", 0), 11: ("bitrate", 4_200_000),
             8: ("asc_17", 0x17), 9: ("conflict_slots", 256)}
    for code, (key, prm) in cases.items():
        every = 2 if code == 9 else 10
        sim, an = run_gen(P.GenConfig(run=1, fault=code, fault_every=every, fault_slot=5,
                                      fault_param=prm))
        assert key in an.issues, (code, key, sorted(an.issues))
        assert sim.gen_faults > 0


def test_gen_burst_stops():
    sim, an = run_gen(P.GenConfig(run=2, count=5), seconds=1.5)
    assert sim.gen_sent == 5 and an.total_packets == 5


def test_fake_rdm_device_late():
    rc = P.RdmResponderConfig(enable=1, mode=1, delay_us=2600, label="Fake")
    sim = Simulator(faults=False)
    sim.write(P.cmd_gen_rdm(rc))
    an, dec = Analyzer(), P.FrameDecoder()
    t = 0.0
    while t < 20:
        sim.advance(0.05)
        t += 0.05
        for typ, pl in dec.feed(sim.read()):
            an.feed(P.decode_message(typ, pl), t)
    assert rc.uid in an.devices and an.devices[rc.uid].label == "Fake"
    assert "rdm_late" in an.issues


def test_gen_without_loopback_is_silent():
    sim, an, dec = Simulator(faults=False), Analyzer(), P.FrameDecoder()
    sim.write(P.cmd_gen_config(P.GenConfig(run=1)))
    t = 0.0
    while t < 3:
        sim.advance(0.05)
        t += 0.05
        for typ, pl in dec.feed(sim.read()):
            an.feed(P.decode_message(typ, pl), t)
        an.tick(t)
    assert an.total_packets == 0 and sim.gen_sent > 100
    assert "los" not in an.issues
    assert an.gen_status.running and an.gen_status.packets_sent > 0


def test_gen_status_layout():
    g = P.GenStatus(1, 0, 5, 1, 2, 3, 1, 0, 1, 7, 2)
    assert len(g.encode()) == 29 and P.GenStatus.decode(g.encode()) == g
    old = P.GenStatus.decode(g.encode()[:21])     # firmware before 0.5.2
    assert old.rdm_requests == 3 and old.rdm_seen == -1


def test_tx_line_checks():
    from dmxanalyser.analysis import judge_tx_line
    expect = {"ok": set(), "open": set(), "heavy": {"tx_heavy"}, "short": {"tx_short"},
              "gnd": {"tx_gnd"}, "contention": {"tx_contention"}}
    for fault, keys in expect.items():
        sim, an, dec = Simulator(faults=False), Analyzer(), P.FrameDecoder()
        sim.line_fault = fault
        sim.write(P.cmd_gen_config(P.GenConfig(run=1)))
        t = 0.0
        while t < 2:
            sim.advance(0.05)
            t += 0.05
            for typ, pl in dec.feed(sim.read()):
                an.feed(P.decode_message(typ, pl), t)
        assert an.tx_hist, fault
        got = {k for k in an.issues if k.startswith("tx_")}
        assert got == keys, (fault, got)
    tl = P.TxLine(0, 10, 2700, 500, 2100, 2200, 2300, 10, -2200, 2200, 3300, 0)
    assert P.TxLine.decode(tl.encode()) == tl


def _record_sim(tmp_path, seconds=3.0, faults=True):
    from dmxanalyser.sources import Recorder
    sim, dec = Simulator(faults=faults), P.FrameDecoder()
    path = str(tmp_path / "rec.dmxlog")
    rec = Recorder(path)
    t = 0.0
    while t < seconds:
        sim.advance(0.05)
        t += 0.05
        for typ, pl in dec.feed(sim.read()):
            rec.write(t, typ, pl)
    rec.close()
    return path


def test_rebuild_playback_reproduces_data_and_faults(tmp_path):
    from dmxanalyser.playback import (RebuildOptions, decode_runs, load_recording,
                                      runs_from_packets)
    rec = load_recording(_record_sim(tmp_path, 6.0))
    assert rec.packets
    runs = [r for ch in runs_from_packets(rec, RebuildOptions(include_rdm=False), 150_000_000)
            for r in ch]
    assert all(0 < (r & 0x7FFF) <= 0x7FFF for r in runs)
    out = decode_runs(runs, 150_000_000)
    dmx_in = [p for p in rec.packets if p.start_code == 0 and p.break_ns >= 88_000]
    dmx_out = [p for p in out if p["data"][:1] == b"\x00"]
    assert len(dmx_out) >= len(dmx_in) - 2
    assert dmx_out[5]["data"][:48] == dmx_in[5].data[:48]
    assert abs(dmx_out[5]["break_us"] - 176) < 1 and abs(dmx_out[5]["mab_us"] - 16) < 1
    bad_in = [p for p in dmx_in if p.flags & P.F_FRAMING_ERROR]
    hits = [p for p in dmx_out if bad_in and bad_in[0].err_slot in p["framing"]]
    assert bad_in and len(hits) == len(bad_in)
    # clean mode removes the framing errors
    runs = [r for ch in runs_from_packets(rec, RebuildOptions(include_rdm=False,
                                                              keep_faults=False), 150_000_000)
            for r in ch]
    assert not [p for p in decode_runs(runs, 150_000_000) if p["framing"]]


def test_edge_playback_is_exact():
    from dmxanalyser.playback import Recording, runs_from_edges
    raw = [(0 << 31) | 26400, (1 << 31) | 2400, (0 << 31) | 600, (1 << 31) | 70000,
           (0 << 31) | 5]
    rec = Recording("x", edges=[P.Edges(1000, 0, raw)], tick_hz=150_000_000)
    runs = [r for ch in runs_from_edges(rec, 150_000_000) for r in ch]
    lows = [r & 0x7FFF for r in runs if not r & 0x8000]
    assert lows == [26400, 600, 5]
    assert sum(r & 0x7FFF for r in runs if r & 0x8000) == 2400 + 70000 + 150_000


def test_sim_plays_runs():
    sim, an, dec = Simulator(faults=False), Analyzer(), P.FrameDecoder()
    runs = [0x8000 | 1000, 26400, 0x8000 | 2400] * 50
    sim.write(P.cmd_play_runs(1, runs))
    sim.write(P.cmd_play_ctrl(P.PLAY_START, prefill_ms=0))
    for _ in range(10):
        sim.advance(0.05)
        for typ, pl in dec.feed(sim.read()):
            an.feed(P.decode_message(typ, pl), 0)
    assert sim.play_log == runs and an.play_status.runs_played == len(runs)
    assert an.transmitting and an.total_packets == 0


def test_edges16_roundtrip():
    runs = [(0 << 31) | 26400, (1 << 31) | 5, (0 << 31) | 0x8000, (1 << 31) | 150_000_000]
    e = P.Edges(123, 2, runs)
    out = list(P.FrameDecoder().feed(P.encode_edges16(e)))
    typ, pl = out[0]
    assert typ == P.MSG_EDGES16 and P.decode_message(typ, pl) == e


def test_long_logger(tmp_path):
    from dmxanalyser.logger import LongLogger
    from dmxanalyser.playback import load_recordings
    from dmxanalyser.sources import read_log
    import glob
    sim, dec, an = Simulator(faults=True), P.FrameDecoder(), Analyzer()
    lg = LongLogger(str(tmp_path), split_minutes=60, split_mb=1, changes_only=False, name="t")
    now = 1_000_000.0
    for _ in range(int(60 / 0.05)):
        sim.advance(0.05)
        now += 0.05
        for typ, pl in dec.feed(sim.read()):
            lg.write(now, typ, pl)
            an.feed(P.decode_message(typ, pl), now)
        lg.periodic(an, now)
    lg.close()
    parts = sorted(glob.glob(str(tmp_path / "t_part*.dmxlog")))
    assert len(parts) >= 2                      # split at 1 MB
    rec = load_recordings(parts)
    assert len(rec.packets) == an.total_packets
    ev = open(tmp_path / "t_events.csv", encoding="utf-8").read()
    assert "Framing errors" in ev and "Break too short" in ev
    assert len(open(tmp_path / "t_stats.csv").read().splitlines()) >= 1
    # a cut-off last record (power loss) is ignored
    with open(parts[-1], "ab") as f:
        f.write(b"\x00\x01\x02")
    assert sum(1 for _ in read_log(parts[-1])) > 0


def test_long_logger_changes_only(tmp_path):
    from dmxanalyser.logger import LongLogger
    sim, dec = Simulator(faults=False, loopback=True), P.FrameDecoder()
    full = LongLogger(str(tmp_path), name="full")
    small = LongLogger(str(tmp_path), name="small", changes_only=True)
    now = 0.0
    sim.write(P.cmd_gen_levels(1, bytes(512)))
    sim.write(P.cmd_gen_config(P.GenConfig(run=1, fault=4, fault_every=50, fault_param=60_000)))
    for _ in range(200):
        sim.advance(0.05)
        now += 0.05
        for typ, pl in dec.feed(sim.read()):
            full.write(now, typ, pl)
            small.write(now, typ, pl)
    full.close()
    small.close()
    assert small.total_bytes < full.total_bytes / 5
    from dmxanalyser.playback import load_recordings
    pk = load_recordings([small.path]).packets
    assert sum(1 for p in pk if p.break_ns < 88_000) == sum(
        1 for p in load_recordings([full.path]).packets if p.break_ns < 88_000) > 0


def test_console_commands():
    from dmxanalyser.console_tab import parse_command
    lv = bytearray(513)
    parse_command("1-10 @ 50%", lv)
    assert lv[1] == lv[10] == 128 and lv[11] == 0
    parse_command("5 @ full", lv)
    assert lv[5] == 255
    parse_command("1,3 @ +10", lv)
    assert lv[1] == 138 and lv[3] == 138
    parse_command("all @ 0", lv)
    assert not any(lv)
    assert parse_command("rubbish", lv).startswith("Use")


def test_investigate_groups_and_checksums():
    from dmxanalyser import investigate as I
    inv = I.Investigator()
    t = 0
    for k in range(60):
        dmx = P.Packet(k, t, 176000, 16000, 0, 22_000_000, 0, 0, 4_000_000, 513, 0, 0xFFFF, 0, 0,
                       bytes(513))
        inv.feed(dmx)
        body = bytes([0x91, 0x12, 0x34, k & 0xFF, 7, 8])
        cs = I._crc16(body, 0xA001, 0xFFFF, True)
        reply = P.Packet(k, t + 22_000_000 + 300_000, 0, 0, 0, 400_000, 0, 0, 4_000_000, 8, 0,
                         0xFFFF, 0, P.F_NO_BREAK, body + bytes([cs & 0xFF, cs >> 8]))
        inv.feed(reply)
        t += 25_000_000
    assert len(inv.groups) == 2
    g = inv.groups[(0x91, True, 8)]
    assert g in inv.unusual()
    assert "after 0x00/513B" in inv.follows(g) and "300 µs" in inv.follows(g)
    st = I.byte_stats([d for _t, d, _p in g.packets])
    assert st[0]["kind"] == "constant" and st[3]["kind"].startswith("counter")
    assert any("MODBUS little-endian" in s for s in I.guess_checksum([d for _t, d, _p in g.packets]))
    assert I.diff_bytes(b"\x01\x02\x03", b"\x01\x05\x03\x04") == [1, 3]
    assert I.FieldNote(1, 2, "id", "u16 BE").decode(body) == str(0x1234)


def test_soft_uart_any_baud():
    from dmxanalyser import investigate as I
    baud = 38400
    bit = 1e9 / baud
    msg = b"Hi\x00\xff"
    segs, t = [], 0.0
    def add(level, n):
        nonlocal t
        if segs and segs[-1][1] == level:
            a, l, d = segs[-1]
            segs[-1] = (a, l, d + n * bit)
        else:
            segs.append((t, level, n * bit))
        t += n * bit
    add(1, 20)
    for b in msg:
        add(0, 1)
        for k in range(8):
            add((b >> k) & 1, 1)
        add(1, 1)                  # 8N1
        add(1, 2)                  # idle
    assert I.guess_baud(segs) == 38400
    out = I.soft_uart(segs, baud)
    assert bytes(b.value for b in out) == msg and not any(b.framing for b in out)


def test_compliance_report():
    from dmxanalyser.compliance import build_report, overall, FAIL, PASS
    rows = build_report(run_sim(10, faults=False))
    v = {r.item: r.verdict for r in rows}
    assert v["Break"] == PASS and v["Framing (2 stop bits)"] == PASS
    assert overall(rows)[1] == 0
    rows = build_report(run_sim(30, faults=True))
    v = {r.item: r.verdict for r in rows}
    assert v["Break"] == FAIL and v["Framing (2 stop bits)"] == FAIL
    assert v["Responder turnaround"] == FAIL and v["Bit time (250 kbit/s ±2%)"] == FAIL
    assert overall(rows)[0].startswith("Does NOT")


def test_firmware_update_helpers(tmp_path, monkeypatch):
    import struct
    from dmxanalyser import firmware as F

    def uf2(fam, n=4):
        out = b""
        for i in range(n):
            blk = struct.pack("<8I", F.UF2_MAGIC0, F.UF2_MAGIC1, 0x2000, 0x10000000 + 256 * i,
                              256, i, n, fam)
            out += blk + bytes(476) + struct.pack("<I", 0x0AB16F30)
        return out
    good = tmp_path / "ok.uf2"
    good.write_bytes(uf2(0xE48BFF59))
    old = tmp_path / "rp2040.uf2"
    old.write_bytes(uf2(F.RP2040_FAMILY))
    junk = tmp_path / "junk.uf2"
    junk.write_bytes(b"x" * 1000)
    assert F.check_uf2(str(good)) is None
    assert "RP2040" in F.check_uf2(str(old))
    assert F.check_uf2(str(junk))
    assert F.parse_version("0.4.0\n") == (0, 4, 0) and F.parse_version("1.2") == (1, 2, 0)
    assert F.parse_version("x") is None
    # a fake bootloader drive
    drive = tmp_path / "RP2350"
    drive.mkdir()
    (drive / "INFO_UF2.TXT").write_text("UF2 Bootloader v1.0\nModel: Raspberry Pi RP2350\n")
    assert F._drive_ok(str(drive))
    seen = []
    F.copy_uf2(str(good), str(drive), seen.append)
    assert (drive / F.UF2_NAME).read_bytes() == good.read_bytes() and seen[-1] == 1.0
    # bundled firmware lookup
    fw = tmp_path / "bundle" / "firmware"
    fw.mkdir(parents=True)
    (fw / F.UF2_NAME).write_bytes(good.read_bytes())
    (fw / "firmware-version.txt").write_text("0.4.0\n")
    monkeypatch.setattr(F, "_bundle_dirs", lambda: [str(fw)])
    path, ver = F.bundled()
    assert path.endswith(F.UF2_NAME) and ver == (0, 4, 0)


def test_standards_page_text():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest = __import__("pytest")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from dmxanalyser.standards_tab import StandardsTab
    app = QApplication.instance() or QApplication([])
    an = run_sim(3, faults=False)
    tab = StandardsTab(lambda: an)
    tab.refresh(force=True)
    assert tab.table.rowCount() == len(tab.rows) > 5
    txt = tab.as_text()
    assert "DMX512" in txt and "Standards check" in txt
    assert app is not None


def test_logic_message_roundtrip():
    from dmxanalyser.logic import LogicStore
    runs = [(1 << 31) | 1000, 50, (1 << 31) | 0x123456, 7]
    m = P.LogicRuns(1, 5_000_000, 3, 1, runs)
    frame = P.encode_message(m)
    (typ, pl), = list(P.FrameDecoder().feed(frame))
    d = P.decode_message(typ, pl)
    assert typ == P.MSG_LOGIC and d == m
    keep = P.LogicRuns(0, 9_000_000, 0, 1, [])
    assert P.LogicRuns.decode(keep.encode()) == keep
    assert P.cmd_set_logic(3, P.PULL_UP) == P.encode_frame(P.CMD_SET_LOGIC, bytes([3, 2]))
    # STATUS carries the probe state, and old STATUS without it still decodes
    st = P.Status(1, 0, 0, 0, 0, 1, 0, {k: 0 for k in P.STATUS_COUNTERS}, 3, 1, 42)
    st2 = P.Status.decode(st.encode())
    assert (st2.logic_mask, st2.logic_pull, st2.logic_dropped) == (3, 1, 42)
    old = P.Status.decode(st.encode()[:struct_size("<QBBBBBI15I")])
    assert old.logic_mask == 0
    store = LogicStore()
    assert store.feed(d, 150_000_000)
    t, lv = store.traces[1].arrays()
    assert list(lv) == [1, 0, 1, 0] and t[0] == 5_000_000


def struct_size(fmt):
    import struct
    return struct.calcsize(fmt)


def test_logic_trace_stats():
    from dmxanalyser.logic import Trace, guess_baud
    hz = 150_000_000
    # 1 kHz, 25 % duty for 10 ms, then a keep-alive 3 ms later
    period = [(1 << 31) | 37_500, 112_500] * 10
    tr2 = Trace()
    tr2.add(0, period, hz, level_after=1)
    tr2.add(13_000_000, [], hz, level_after=1)
    assert tr2.end_ns == 13_000_000 and tr2.level == 1
    s = tr2.stats(0, 10_000_000)
    assert abs(s["freq"] - 1000) < 1e-6
    assert abs(s["duty"] - 0.25) < 1e-3
    assert abs(s["min_high"] - 250_000) < 1 and abs(s["min_low"] - 750_000) < 1
    x, y = tr2.window(2_100_000, 2_600_000)
    assert len(x) == len(y) + 1 and x[0] == 2_100_000 and x[-1] == 2_600_000
    assert list(y) == [1, 0]
    assert guess_baud(1e9 / 9600) == 9600 and guess_baud(1e9 / 250_000 * 1.01) == 250_000
    assert guess_baud(1e9 / 7000) is None


def test_sim_logic_probe():
    from dmxanalyser.logic import LogicStore
    sim = Simulator(faults=False)
    sim.write(P.cmd_set_logic(3))
    sim.advance(0.5)
    store = LogicStore()
    dec = P.FrameDecoder()
    n = 0
    for typ, pl in dec.feed(sim.read()):
        m = P.decode_message(typ, pl)
        if isinstance(m, P.LogicRuns):
            store.feed(m, 150_000_000)
            n += 1
    assert n > 2
    end = store.latest_ns()
    s1 = store.traces[1].stats(end - 100e6, end)
    assert abs(s1["freq"] - 1000) < 1 and abs(s1["duty"] - 0.25) < 0.01
    s0 = store.traces[0].stats(end - 300e6, end)
    assert s0["baud"] == 9600


def test_spreads_render_and_overlap():
    from dmxanalyser.spreads import Spread, problems, render
    a = Spread(1, 5, 0, 100)
    assert a.values() == {1: 0, 2: 25, 3: 50, 4: 75, 5: 100}
    # backwards address range and falling values
    assert Spread(10, 8, 255, 0).values() == {10: 255, 9: 128, 8: 0}
    assert Spread(20, 20, 0, 200).values() == {20: 0}
    out = render([a, Spread(6, 6, 7, 7), Spread(512, 510, 255, 253)])
    assert len(out) == 512
    assert list(out[:7]) == [0, 25, 50, 75, 100, 7, 0]
    assert list(out[509:]) == [253, 254, 255]
    full = render([Spread(1, 512, 0, 255)])
    assert full[0] == 0 and full[511] == 255 and list(full) == sorted(full)
    assert render([]) == bytes(512)
    # overlaps flag both spreads, touching ranges are fine
    assert problems([a, Spread(6, 9, 0, 0)]) == {}
    bad = problems([a, Spread(9, 12, 0, 0), Spread(7, 5, 0, 0)])
    assert set(bad) == {0, 2} and "5" in bad[0]
    assert "address" in problems([Spread(0, 4, 0, 0)])[0]
    assert "value" in problems([Spread(1, 4, 0, 300)])[0]
    try:
        render([a, Spread(3, 4, 0, 0)])
        raise AssertionError("overlap not refused")
    except ValueError as e:
        assert "overlaps" in str(e)


def test_generator_spreads_sent():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest = __import__("pytest")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from dmxanalyser.gen_tab import GeneratorTab, SPREADS
    from dmxanalyser.spreads import Spread
    app = QApplication.instance() or QApplication([])
    sent = []
    tab = GeneratorTab(sent.append, lambda *_: None)
    tab.set_connected(True)
    tab.pattern.setCurrentIndex(SPREADS)
    tab.set_spreads([Spread(1, 3, 0, 254), Spread(10, 11, 50, 60)])
    tab.btn_run.setChecked(True)

    def levels():
        out = bytearray(512)
        for frame in sent:
            (typ, pl), = list(P.FrameDecoder().feed(frame))
            if typ == P.CMD_GEN_LEVELS:
                off = pl[0] | pl[1] << 8
                out[off - 1:off - 1 + len(pl) - 2] = pl[2:]
        return out
    lv = levels()
    assert list(lv[:4]) == [0, 127, 254, 0] and list(lv[9:12]) == [50, 60, 0]
    # an overlapping edit is flagged and leaves the output alone
    sent.clear()
    tab.add_spread(2, 4, 9, 9)
    assert not any(list(P.FrameDecoder().feed(f))[0][0] == P.CMD_GEN_LEVELS for f in sent)
    assert "overlaps" in tab.spread_msg.text()
    tab.spread_table.selectRow(2)
    tab._remove_spreads()
    assert len(tab.spreads()) == 2 and "overlaps" not in tab.spread_msg.text()
    tab.btn_run.setChecked(False)
    assert app is not None


def test_rdm_device_tab_start_stop():
    import os
    import time
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest = __import__("pytest")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from dmxanalyser.rdm_tab import RdmDeviceTab
    app = QApplication.instance() or QApplication([])
    sent = []
    tab = RdmDeviceTab(sent.append, lambda *_: None)
    tab.set_connected(True)

    def cfgs():
        out = []
        for frame in sent:
            for typ, pl in P.FrameDecoder().feed(frame):
                if typ == P.CMD_GEN_RDM:
                    out.append(P.RdmResponderConfig.decode(pl))
        return out

    def status(on, running=0):
        tab.sent_at = time.monotonic() - 1        # past the settle time
        tab.show_status(P.GenStatus(running, 0, 0, 0, 0, 0, on, 0, 0))

    tab.btn_on.click()                            # starts at once, no Apply
    assert [c.enable for c in cfgs()] == [1] and tab.btn_on.text() == "Stop fake device"
    status(1)
    sent.clear()
    tab.btn_on.click()                            # and stops
    assert [c.enable for c in cfgs()] == [0] and not tab.btn_on.isChecked()
    status(0)
    assert not tab.btn_on.isChecked()
    # can't start while the generator sends; it says why
    status(0, running=1)
    assert not tab.btn_on.isEnabled() and "Stop it first" in tab.status.text()
    status(0, running=0)
    assert tab.btn_on.isEnabled()
    # the analyser refused (or rebooted): the button follows the device
    tab.btn_on.click()
    status(0)
    assert not tab.btn_on.isChecked()
    # reconnect re-sends a running device
    tab.btn_on.click()
    sent.clear()
    tab.set_connected(False)
    tab.set_connected(True)
    assert [c.enable for c in cfgs()] == [1]
    # settings changes while on are sent without Apply
    sent.clear()
    tab.addr.setValue(17)
    tab.debounce.timeout.emit()
    assert cfgs() and cfgs()[-1].start_address == 17 and cfgs()[-1].enable == 1
    assert app is not None


def test_simulator_one_transceiver():
    from dmxanalyser.simulator import Simulator
    sim = Simulator()

    def msgs():
        return [P.decode_message(t, pl) for t, pl in P.FrameDecoder().feed(sim.read())]
    sim.write(P.cmd_gen_rdm(P.RdmResponderConfig(enable=1)))
    assert [m.responder_on for m in msgs() if isinstance(m, P.GenStatus)] == [1]
    sim.write(P.cmd_gen_config(P.GenConfig(run=1)))
    st = [m for m in msgs() if isinstance(m, P.GenStatus)]
    assert st and st[-1].refused == 4 and not st[-1].running
    sim.write(P.cmd_gen_rdm(P.RdmResponderConfig(enable=0)))
    sim.write(P.cmd_gen_config(P.GenConfig(run=1)))
    st = [m for m in msgs() if isinstance(m, P.GenStatus)]
    assert st[-1].running and st[-1].refused == 0
    sim.write(P.cmd_gen_rdm(P.RdmResponderConfig(enable=1)))
    out = msgs()
    assert [m.responder_on for m in out if isinstance(m, P.GenStatus)] == [0]
    assert any(isinstance(m, P.Log) and "refused" in m.text for m in out)
