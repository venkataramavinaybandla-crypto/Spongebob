# Role: Unit tests for Phase 3 Network Twin modeling, RTT error, and single-hop what-if.
# Inputs: Saved tracert fixture (no live network) and fixed RNG seeds.
# Output: Pytest checks for delay math, gap/negative flags, honest % error, and what-if deltas.
# Threats: Hidden negative clamping or mismatched seeds between before/after simulations.
# Stack: Python 3, pytest, spongebob.twin, spongebob.engine.

from __future__ import annotations

from pathlib import Path

import pytest

from spongebob.engine import Flow
from spongebob.twin import (
    TraceResult,
    build_twin_from_trace,
    parse_tracert_output,
    run_what_if,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _load_fixture_trace() -> TraceResult:
    raw = (FIXTURES / "tracert_sample.txt").read_text(encoding="utf-8")
    hops, dest_ip, reached = parse_tracert_output(raw, "example.test")
    return TraceResult(
        target="example.test",
        resolved_ip=dest_ip,
        hops=hops,
        reached_destination=reached,
        incomplete=not reached,
        platform="win32",
        status="ok",
        message="ok",
    )


def test_build_twin_estimates_delays_flags_gaps_and_negatives() -> None:
    trace = _load_fixture_trace()
    # Fixture medians: h1=0.5, h2=12.0, h3=no reply, h4=28.0, h5=24.0, h6=42.0
    twin = build_twin_from_trace(trace, measured_rtt_ms=50.0)

    assert twin.label == "ESTIMATED"
    assert twin.has_gaps is True
    assert twin.has_negative_deltas is True
    assert len(twin.hops) == 6

    assert twin.hops[0].estimated_delay_ms == pytest.approx(0.25)
    assert twin.hops[1].estimated_delay_ms == pytest.approx(5.75)

    # Gap hop (silent): delay is None (unavailable), NOT fabricated
    assert twin.hops[2].status == "no reply"
    assert twin.hops[2].estimated_delay_ms is None
    assert twin.hops[2].delay_label == "unavailable"

    # Hop after gap flagged with gap_before=True
    assert twin.hops[3].gap_before is True
    assert twin.hops[3].estimated_delay_ms == pytest.approx(8.0)

    # Negative delta hop (24 - 28) / 2 = -2.0 -> clamped to 0.0 AND flagged!
    assert twin.hops[4].negative_delta is True
    assert twin.hops[4].raw_delta_ms == pytest.approx(-2.0)
    assert twin.hops[4].estimated_delay_ms == pytest.approx(0.0)

    # Hop 6: (42 - 24) / 2 = 9.0
    assert twin.hops[5].estimated_delay_ms == pytest.approx(9.0)

    # Predicted RTT = 2 * (0.25 + 5.75 + 0 + 8.0 + 0 + 9.0) = 46.0 ms
    # Measured RTT = 50.0 ms -> error = -4.0 ms (-8.0%) (NO tuning!)
    assert twin.comparison.predicted_rtt_ms == pytest.approx(46.0)
    assert twin.comparison.measured_rtt_ms == pytest.approx(50.0)
    assert twin.comparison.measured_label == "MEASURED"
    assert twin.comparison.error_ms == pytest.approx(-4.0)
    assert twin.comparison.error_pct == pytest.approx(-8.0)

    # Unavailable measured RTT stays None
    no_meas = build_twin_from_trace(trace, measured_rtt_ms=None)
    assert no_meas.comparison.measured_rtt_ms is None
    assert no_meas.comparison.measured_label == "unavailable"
    assert no_meas.comparison.error_pct is None


def test_run_what_if_single_hop_delay_and_loss_same_seed() -> None:
    twin = build_twin_from_trace(_load_fixture_trace(), measured_rtt_ms=46.0)
    flow = Flow(packet_count=30, interval_ms=10.0, size_bytes=64)

    wi_delay = run_what_if(twin, flow, hop_index=1, new_delay_ms=25.75, seed=42)
    assert wi_delay.label == "SIMULATED"
    assert wi_delay.seed == 42
    # Adding 20ms one-way delay adds 40ms round-trip
    assert wi_delay.delta_avg_rtt_ms == pytest.approx(40.0)
    assert wi_delay.delta_delivered == 0

    wi_loss = run_what_if(twin, flow, hop_index=3, new_loss_pct=30.0, seed=42)
    assert wi_loss.after.summary.permanently_lost > wi_loss.before.summary.permanently_lost
    assert wi_loss.delta_permanently_lost > 0

    with pytest.raises(ValueError, match="exactly one"):
        run_what_if(twin, flow, hop_index=0, new_delay_ms=5.0, new_loss_pct=5.0)
    with pytest.raises(ValueError, match="exactly one"):
        run_what_if(twin, flow, hop_index=0)
    with pytest.raises(IndexError):
        run_what_if(twin, flow, hop_index=99, new_delay_ms=5.0)
