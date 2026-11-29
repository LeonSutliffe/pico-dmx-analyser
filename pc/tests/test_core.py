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
