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
    g = P.GenStatus(1, 0, 5, 1, 2, 3, 1, 0, 1)
    assert len(g.encode()) == 21 and P.GenStatus.decode(g.encode()) == g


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
