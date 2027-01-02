# Role: Regression and invariant tests for Phase 1 Packet Journey simulation.
# Inputs: Synthetic 1-30 hop paths, Flow configs, and fixed RNG seeds (no live network).
# Output: Pytest assertions verifying conservation, retries, timing fields, and limits.
# Threats: Silent accounting drift or broken backward compatibility in Simulator.run().
# Stack: Python 3, pytest, spongebob.engine.

from __future__ import annotations

import pytest

from spongebob.engine import (
    Flow,
    Hop,
    JourneyResult,
    default_path,
    simulate,
    simulate_journeys,
)


def test_journey_supports_1_to_30_hops_and_rejects_out_of_range() -> None:
    flow = Flow(packet_count=5, interval_ms=10.0, size_bytes=64)

    res1 = simulate_journeys(flow, [Hop(name="h1", delay_ms=10.0)], seed=1)
    assert res1.summary.hop_count == 1
    assert res1.summary.delivered == 5
    assert res1.summary.avg_rtt_ms == pytest.approx(20.0)
    assert res1.label == "SIMULATED"

    hops30 = [Hop(name=f"h{i}", delay_ms=1.0) for i in range(1, 31)]
    res30 = simulate_journeys(flow, hops30, seed=1)
    assert res30.summary.hop_count == 30
    assert res30.summary.delivered == 5
    assert res30.summary.avg_rtt_ms == pytest.approx(60.0)
    assert len(res30.journeys[0].hops) == 60  # 30 outbound + 30 inbound

    with pytest.raises(ValueError, match="between 1 and 30"):
        simulate_journeys(flow, [], seed=1)
    with pytest.raises(ValueError, match="between 1 and 30"):
        simulate_journeys(flow, [Hop(name=f"h{i}") for i in range(31)], seed=1)


def test_journey_conservation_entered_equals_dropped_plus_forwarded() -> None:
    hops = [
        Hop(name="edge", delay_ms=5.0, jitter_ms=2.0, loss_pct=10.0),
        Hop(name="core", delay_ms=15.0, bandwidth_kbps=16.0, queue_limit_packets=2, loss_pct=5.0),
        Hop(name="dest", delay_ms=10.0, loss_pct=15.0),
    ]
    flow = Flow(packet_count=80, interval_ms=5.0, size_bytes=128)
    for retransmit in (False, True):
        res = simulate_journeys(
            flow,
            hops,
            seed=42,
            round_trip=True,
            retransmit=retransmit,
            retransmit_timeout_ms=200.0,
            max_retries=3,
        )
        assert isinstance(res, JourneyResult)
        for st in res.summary.per_hop_stats:
            assert st.entered == st.dropped + st.forwarded
        assert res.summary.delivered + res.summary.permanently_lost == flow.packet_count


def test_journey_per_packet_and_per_hop_timing_fields() -> None:
    hops = [
        Hop(name="a", delay_ms=5.0, bandwidth_kbps=8.0),
        Hop(name="b", delay_ms=10.0),
    ]
    flow = Flow(packet_count=3, interval_ms=10.0, size_bytes=64)
    res = simulate_journeys(flow, hops, seed=7, round_trip=True)

    assert len(res.journeys) == 3
    # Packet 1 sees queue wait on hop 'a' outbound (64*8/8 = 64ms tx > 10ms interval)
    p1 = res.journeys[1]
    assert p1.seq == 1
    assert p1.attempt == 1
    assert p1.original_seq == 1
    assert p1.payload == "TEST-0001-A1"
    assert p1.size_bytes == 64
    assert p1.send_time_ms == pytest.approx(10.0)
    assert p1.outcome == "delivered"
    assert p1.drop_hop is None
    assert p1.drop_direction is None
    assert p1.drop_reason is None
    first_hop = p1.hops[0]
    assert first_hop.direction == "outbound"
    assert first_hop.queue_wait_ms > 0.0
    assert first_hop.link_delay_ms == pytest.approx(69.0)  # 64ms tx + 5ms delay
    assert first_hop.departure_ms == pytest.approx(
        first_hop.arrival_ms + first_hop.queue_wait_ms + first_hop.link_delay_ms
    )
    assert p1.total_time_ms == pytest.approx(p1.hops[-1].departure_ms - p1.send_time_ms)


def test_journey_retransmission_default_off_and_retry_links() -> None:
    hops = [Hop(name="flaky", delay_ms=10.0, loss_pct=50.0)]
    flow = Flow(packet_count=20, interval_ms=50.0, size_bytes=64)

    off = simulate_journeys(flow, hops, seed=99)
    assert off.retransmit is False
    assert off.summary.retries == 0
    assert all(j.attempt == 1 for j in off.journeys)

    on = simulate_journeys(
        flow,
        hops,
        seed=99,
        retransmit=True,
        retransmit_timeout_ms=250.0,
        max_retries=3,
    )
    assert on.summary.retries > 0
    assert on.summary.delivered >= off.summary.delivered
    for j in on.journeys:
        assert j.original_seq == j.seq
        assert 1 <= j.attempt <= 4
        if j.attempt > 1:
            assert j.send_time_ms == pytest.approx(j.seq * 50.0 + (j.attempt - 1) * 250.0)

    # 100% loss with max_retries=3 -> exactly 4 attempts per original packet
    dead = simulate_journeys(
        Flow(packet_count=3, interval_ms=10.0),
        [Hop(name="hole", delay_ms=5.0, loss_pct=100.0)],
        seed=1,
        retransmit=True,
        retransmit_timeout_ms=100.0,
        max_retries=3,
    )
    assert dead.summary.original_packets == 3
    assert dead.summary.retries == 9
    assert dead.summary.delivered == 0
    assert dead.summary.permanently_lost == 3

    with pytest.raises(ValueError, match="between 0 and 3"):
        simulate_journeys(flow, hops, seed=1, retransmit=True, max_retries=4)


def test_journey_seed_determinism_and_existing_simulator_unchanged() -> None:
    hops = default_path(delay_ms=10.0, jitter_ms=3.0, loss_pct=5.0)
    flow = Flow(packet_count=30, interval_ms=10.0, size_bytes=64)

    r1 = simulate_journeys(flow, hops, seed=42)
    r2 = simulate_journeys(flow, hops, seed=42)
    assert r1 == r2

    # Existing Simulator.run() stays unchanged and deterministic
    s1 = simulate(flow, path=hops, seed=42)
    s2 = simulate(flow, path=hops, seed=42)
    assert s1 == s2
