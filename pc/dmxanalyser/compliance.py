"""Standards check: measured values against DMX512-A (ANSI E1.11), RDM (ANSI E1.20) and
RS-485 (TIA-485-A) limits, from what the analyser captured."""
from __future__ import annotations

from dataclasses import dataclass

from . import analysis as A

PASS, FAIL, MARGINAL, NA = "PASS", "FAIL", "MARGINAL", "not seen"


@dataclass
class Row:
    section: str
    item: str
    limit: str
    measured: str
    verdict: str
    note: str = ""


def _fmt(s: A.Stat, unit: str, dig=1, scale=1.0):
    if not s.n:
        return "–"
    return (f"min {s.min * scale:,.{dig}f}  avg {s.avg * scale:,.{dig}f}  max {s.max * scale:,.{dig}f} {unit}"
            f"  (n={s.n:,})")


def _range(s: A.Stat, lo=None, hi=None, warn_lo=None, warn_hi=None, scale=1.0):
    if not s.n:
        return NA
    mn, mx = s.min * scale, s.max * scale
    if (lo is not None and mn < lo) or (hi is not None and mx > hi):
        return FAIL
    if (warn_lo is not None and mn < warn_lo) or (warn_hi is not None and mx > warn_hi):
        return MARGINAL
    return PASS


def _count(an, *keys):
    return sum(an.issues[k].count for k in keys if k in an.issues)


def build_report(an: A.Analyzer) -> list[Row]:
    S = an.stats
    rows: list[Row] = []
    dmx_n = an.sc_counts.get(0, 0)
    sec = "DMX512-A (ANSI E1.11)"
    rows += [
        Row(sec, "Null start code packets present", "at least one 0x00 packet",
            f"{dmx_n:,} packets", PASS if dmx_n else FAIL if an.total_packets else NA),
        Row(sec, "Bit time (250 kbit/s ±2%)", "3.92 – 4.08 µs", _fmt(S["bit"], "ns", 0),
            _range(S["bit"], 3920, 4080)),
        Row(sec, "Break", "≥ 92 µs sent (receivers accept ≥ 88 µs)", _fmt(S["break"], "µs"),
            _range(S["break"], lo=88, warn_lo=92),
            "Between 88 and 92 µs works with receivers but is below the transmitter minimum"),
        Row(sec, "Mark after break (MAB)", "≥ 12 µs sent (receivers ≥ 8 µs), < 1 s",
            _fmt(S["mab"], "µs"), _range(S["mab"], lo=8, warn_lo=12, hi=1e6)),
        Row(sec, "Mark before break (MBB)", "< 1 s", _fmt(S["mbb"], "µs"),
            _range(S["mbb"], hi=1e6)),
        Row(sec, "Inter-slot time (longest)", "< 1 s", _fmt(S["gap_max"], "µs"),
            _range(S["gap_max"], hi=1e6)),
        Row(sec, "Break-to-break time", "1.204 ms – 1.25 s", _fmt(S["period"], "ms", 2),
            _range(S["period"], lo=1.204, hi=1250)),
        Row(sec, "Data slots per packet", "1 – 512", _fmt(S["slots"], "slots", 0),
            FAIL if _count(an, "truncated") else _range(S["slots"], lo=1, hi=512)),
        Row(sec, "Framing (2 stop bits)", "no framing errors",
            f"{_count(an, 'framing'):,} packets with errors",
            (FAIL if _count(an, "framing") else PASS) if an.total_packets else NA),
        Row(sec, "Second stop bit complete", "not cut short", f"{_count(an, 'stop2'):,} packets",
            (MARGINAL if _count(an, "stop2") else PASS) if an.total_packets else NA),
        Row(sec, "Line glitches", "none (not a spec limit)", f"{_count(an, 'glitch'):,} packets",
            (MARGINAL if _count(an, "glitch") else PASS) if an.total_packets else NA,
            "Pulses under 1 µs: noise or reflections"),
        Row(sec, "Refresh continuity", "no gaps over 1.25 s",
            f"{_count(an, 'refresh_slow', 'los'):,} long gaps, {_count(an, 'dropout'):,} short dropouts",
            (FAIL if _count(an, "refresh_slow", "los") else
             MARGINAL if _count(an, "dropout") else PASS) if dmx_n else NA),
    ]
    rdm_n = an.sc_counts.get(0xCC, 0)
    sec = "RDM (ANSI E1.20)"
    rows += [
        Row(sec, "Controller break", "176 – 352 µs", _fmt(S["rdm_ctl_break"], "µs"),
            _range(S["rdm_ctl_break"], 176, 352)),
        Row(sec, "Controller MAB", "12 – 88 µs", _fmt(S["rdm_ctl_mab"], "µs"),
            _range(S["rdm_ctl_mab"], 11.88, 88)),
        Row(sec, "Responder break", "176 – 352 µs", _fmt(S["rdm_rsp_break"], "µs"),
            _range(S["rdm_rsp_break"], 176, 352)),
        Row(sec, "Responder MAB", "12 – 88 µs", _fmt(S["rdm_rsp_mab"], "µs"),
            _range(S["rdm_rsp_mab"], 11.88, 88)),
        Row(sec, "Responder turnaround", "176 µs – 2.0 ms", _fmt(S["rdm_response"], "µs", 0),
            _range(S["rdm_response"], lo=176, hi=2000)),
        Row(sec, "Inter-slot time", "≤ 2.1 ms", _fmt(S["rdm_interslot"], "µs"),
            _range(S["rdm_interslot"], hi=2100)),
        Row(sec, "Checksums", "all correct", f"{_count(an, 'rdm_checksum'):,} bad of {rdm_n:,}",
            (FAIL if _count(an, "rdm_checksum") else PASS) if rdm_n else NA),
        Row(sec, "Message length field", "matches the data", f"{_count(an, 'rdm_length'):,} bad",
            (FAIL if _count(an, "rdm_length") else PASS) if rdm_n else NA),
        Row(sec, "Transaction numbers", "reply matches request", f"{_count(an, 'rdm_tn'):,} mismatches",
            (FAIL if _count(an, "rdm_tn") else PASS) if rdm_n else NA),
        Row(sec, "Replies to unicast requests", "every request answered",
            f"{_count(an, 'rdm_noresp'):,} unanswered",
            (MARGINAL if _count(an, "rdm_noresp") else PASS) if rdm_n else NA,
            "A missing reply can also be a device that's off or not there"),
        Row(sec, "Device addresses", "no overlapping footprints",
            f"{len(an.address_overlaps())} overlap(s) among {len(an.devices)} device(s)",
            (MARGINAL if an.address_overlaps() else PASS) if an.devices else NA,
            "Overlaps are a patching problem, not a protocol fault"),
    ]
    sec = "Line (TIA-485-A)"
    rows += [
        Row(sec, "Differential voltage", "≥ 1.5 V driven (receivers need ≥ 0.2 V)",
            _fmt(S["diff"], "V", 2), _range(S["diff"], lo=0.2, warn_lo=1.5)),
        Row(sec, "Common-mode voltage", "−7 … +12 V", _fmt(S["cm"], "V", 2),
            _range(S["cm"], lo=-7, hi=12, warn_lo=-1, warn_hi=6),
            "Outside −1 … +6 V usually means a ground difference"),
        Row(sec, "Both lines driven", "A and B both switching",
            "one line dead" if _count(an, "line_a_dead", "line_b_dead") else
            ("ok" if S["diff"].n else "–"),
            (FAIL if _count(an, "line_a_dead", "line_b_dead") else PASS) if S["diff"].n else NA),
    ]
    return rows


def overall(rows):
    fails = sum(1 for r in rows if r.verdict == FAIL)
    marg = sum(1 for r in rows if r.verdict == MARGINAL)
    tested = sum(1 for r in rows if r.verdict != NA)
    if not tested:
        return "No data yet", fails, marg, tested
    if fails:
        return "Does NOT meet the standards", fails, marg, tested
    if marg:
        return "Meets the standards, with marginal results", fails, marg, tested
    return "Meets the standards", fails, marg, tested
