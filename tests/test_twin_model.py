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
    # Suffix-min cum:  h1=0.5, h2=12.0, h3=None,     h4=24.0, h5=24.0, h6=42.0
    twin = build_twin_from_trace(trace, measured_rtt_ms=50.0)

    assert twin.label == "ESTIMATED (calibrated from trace)"
    assert twin.has_gaps is True
    assert twin.has_negative_deltas is True
    assert twin.estimate_incomplete is False
    assert len(twin.hops) == 6

    assert twin.hops[0].cumulative_rtt_ms == pytest.approx(0.5)
    assert twin.hops[0].estimated_delay_ms == pytest.approx(0.25)
    assert twin.hops[1].cumulative_rtt_ms == pytest.approx(12.0)
    assert twin.hops[1].estimated_delay_ms == pytest.approx(5.75)

    # Gap hop (silent): delay is None (unavailable), NOT fabricated
    assert twin.hops[2].status == "no reply"
    assert twin.hops[2].cumulative_rtt_ms is None
    assert twin.hops[2].estimated_delay_ms is None
    assert twin.hops[2].delay_label == "unavailable"

    # Hop after gap flagged with gap_before=True; cum_rtt=min(28,24,42)=24 -> (24-12)/2=6.0
    assert twin.hops[3].gap_before is True
    assert twin.hops[3].cumulative_rtt_ms == pytest.approx(24.0)
    assert twin.hops[3].estimated_delay_ms == pytest.approx(6.0)

    # Negative raw delta hop (24 - 28) / 2 = -2.0 -> cum=24, delay=0.0 AND flagged!
    assert twin.hops[4].negative_delta is True
    assert twin.hops[4].raw_delta_ms == pytest.approx(-2.0)
    assert twin.hops[4].cumulative_rtt_ms == pytest.approx(24.0)
    assert twin.hops[4].estimated_delay_ms == pytest.approx(0.0)

    # Hop 6: (42 - 24) / 2 = 9.0
    assert twin.hops[5].cumulative_rtt_ms == pytest.approx(42.0)
    assert twin.hops[5].estimated_delay_ms == pytest.approx(9.0)

    # Predicted RTT = 2 * (0.25 + 5.75 + 0 + 6.0 + 0 + 9.0) = 42.0 ms (calibrated from trace)
    # Measured RTT = 50.0 ms -> error = -8.0 ms (-16.0%) (NO tuning!)
    assert twin.comparison.predicted_rtt_ms == pytest.approx(42.0)
    assert twin.comparison.predicted_label == "ESTIMATED (calibrated from trace)"
    assert twin.comparison.measured_rtt_ms == pytest.approx(50.0)
    assert twin.comparison.measured_label == "MEASURED"
    assert twin.comparison.error_ms == pytest.approx(-8.0)
    assert twin.comparison.error_pct == pytest.approx(-16.0)

    # Unavailable measured RTT stays None
    no_meas = build_twin_from_trace(trace, measured_rtt_ms=None)
    assert no_meas.comparison.measured_rtt_ms is None
    assert no_meas.comparison.measured_label == "unavailable"
    assert no_meas.comparison.error_pct is None


def test_build_twin_noisy_google_fixture_and_incomplete_flag() -> None:
    raw = (FIXTURES / "tracert_noisy_google.txt").read_text(encoding="utf-8")
    hops, dest_ip, reached = parse_tracert_output(raw, "google.com")
    trace = TraceResult(
        target="google.com",
        resolved_ip=dest_ip,
        hops=hops,
        reached_destination=reached,
        incomplete=not reached,
        platform="win32",
        status="ok",
        message="ok",
    )
    twin = build_twin_from_trace(trace, measured_rtt_ms=20.0)

    # Medians: [2, 3, 31, 8, 4, 4, 17, 26, 16, 17]
    # Suffix min: [2, 3, 4, 4, 4, 4, 16, 16, 16, 17]
    # One-way delays: [1.0, 0.5, 0.5, 0.0, 0.0, 0.0, 6.0, 0.0, 0.0, 0.5] -> sum=8.5 -> RTT=17.0ms
    assert twin.has_negative_deltas is True
    assert twin.estimate_incomplete is False
    assert [h.cumulative_rtt_ms for h in twin.hops] == [
        pytest.approx(v) for v in (2.0, 3.0, 4.0, 4.0, 4.0, 4.0, 16.0, 16.0, 16.0, 17.0)
    ]
    assert [h.estimated_delay_ms for h in twin.hops] == [
        pytest.approx(v) for v in (1.0, 0.5, 0.5, 0.0, 0.0, 0.0, 6.0, 0.0, 0.0, 0.5)
    ]
    assert twin.hops[3].negative_delta is True  # 8 < 31
    assert twin.hops[4].negative_delta is True  # 4 < 8
    assert twin.hops[8].negative_delta is True  # 16 < 26
    assert twin.comparison.predicted_rtt_ms == pytest.approx(17.0)
    assert twin.comparison.error_ms == pytest.approx(-3.0)
    assert twin.comparison.error_pct == pytest.approx(-15.0)

    # Incomplete trace (destination not reached) marks estimate incomplete,
    # labels prediction "partial path", and reports % error as "not comparable"
    inc_trace = TraceResult(
        target="google.com",
        resolved_ip=dest_ip,
        hops=hops[:-1],
        reached_destination=False,
        incomplete=True,
        platform="win32",
        status="incomplete",
        message="incomplete",
    )
    inc_twin = build_twin_from_trace(inc_trace, measured_rtt_ms=45.0)
    assert inc_twin.estimate_incomplete is True
    assert inc_twin.incomplete_trace is True
    assert "partial path" in inc_twin.comparison.predicted_label
    assert inc_twin.comparison.error_label == "not comparable"
    assert inc_twin.comparison.error_pct is None
    assert inc_twin.comparison.error_ms is None
    assert inc_twin.comparison.measured_rtt_ms == pytest.approx(45.0)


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
