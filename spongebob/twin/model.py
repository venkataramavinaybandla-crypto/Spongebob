# Role: Build a simulated Network Twin from a real TraceResult and run single-hop what-if tests.
# Inputs: TraceResult, optional separately measured end-to-end RTT, Flow, seed, and what-if delta.
# Output: TwinModel with per-hop delay estimates, gap/negative flags, % error, and WhatIfResult.
# Threats: Silent hops mistaken for 0ms links or hidden prediction error; flagged explicitly.
# Stack: Python 3 stdlib (dataclasses, typing), spongebob.engine, spongebob.twin.trace.

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

from spongebob.engine import Flow, Hop, JourneyResult, simulate_journeys

from .trace import TraceResult

ValueLabel = Literal["MEASURED", "ESTIMATED", "SIMULATED", "unavailable"]


@dataclass(frozen=True)
class TwinHop:
    """One hop in a Network Twin combining MEASURED trace data and ESTIMATED link delay."""

    hop_number: int
    name: str
    ip: str | None
    hostname: str | None
    status: Literal["replied", "no reply"]
    measured_median_rtt_ms: float | None
    raw_delta_ms: float | None
    estimated_delay_ms: float | None
    negative_delta: bool
    gap_before: bool
    sim_hop: Hop
    measured_label: Literal["MEASURED", "unavailable"]
    delay_label: Literal["ESTIMATED", "unavailable"]
    location: Literal["unavailable"] = "unavailable"


@dataclass(frozen=True)
class RttComparison:
    """Honest comparison between predicted RTT (ESTIMATED) and separately measured RTT (MEASURED)."""

    predicted_rtt_ms: float
    measured_rtt_ms: float | None
    error_ms: float | None
    error_pct: float | None
    predicted_label: Literal["ESTIMATED"] = "ESTIMATED"
    measured_label: Literal["MEASURED", "unavailable"] = "unavailable"


@dataclass(frozen=True)
class TwinModel:
    """Simulated Network Twin constructed from a TraceResult."""

    target: str
    hops: tuple[TwinHop, ...]
    sim_hops: tuple[Hop, ...]
    comparison: RttComparison
    has_gaps: bool
    has_negative_deltas: bool
    incomplete_trace: bool
    trace_status: str
    trace_message: str
    label: Literal["ESTIMATED"] = "ESTIMATED"


@dataclass(frozen=True)
class WhatIfResult:
    """Before vs after comparison when changing exactly one hop's delay or loss."""

    hop_index: int
    hop_name: str
    change_desc: str
    seed: int | None
    before: JourneyResult
    after: JourneyResult
    delta_avg_rtt_ms: float | None
    delta_delivered: int
    delta_permanently_lost: int
    delta_retries: int
    label: Literal["SIMULATED"] = "SIMULATED"


def compare_predicted_vs_measured(
    predicted_rtt_ms: float,
    measured_rtt_ms: float | None,
) -> RttComparison:
    """Compare predicted end-to-end RTT against a separate measurement without hiding error."""
    if measured_rtt_ms is None:
        return RttComparison(
            predicted_rtt_ms=predicted_rtt_ms,
            measured_rtt_ms=None,
            error_ms=None,
            error_pct=None,
            measured_label="unavailable",
        )
    err_ms = predicted_rtt_ms - measured_rtt_ms
    err_pct = (err_ms / measured_rtt_ms * 100.0) if measured_rtt_ms > 0.0 else None
    return RttComparison(
        predicted_rtt_ms=predicted_rtt_ms,
        measured_rtt_ms=measured_rtt_ms,
        error_ms=err_ms,
        error_pct=err_pct,
        measured_label="MEASURED",
    )


def build_twin_from_trace(
    trace: TraceResult,
    *,
    measured_rtt_ms: float | None = None,
) -> TwinModel:
    """Construct a TwinModel using link_delay = max(0, (median_i - median_prev) / 2)."""
    if not trace.hops:
        raise ValueError("Cannot build Network Twin from a trace with zero hops.")

    twin_hops: list[TwinHop] = []
    sim_hops: list[Hop] = []
    prev_median: float | None = None
    saw_gap = False
    has_gaps = False
    has_negative = False

    for th in trace.hops:
        if th.status == "no reply" or th.median_rtt_ms is None:
            saw_gap = True
            has_gaps = True
            hop_name = f"hop{th.hop_number}:no-reply"
            sim_hop = Hop(name=hop_name, delay_ms=0.0, jitter_ms=0.0, loss_pct=0.0)
            twin_hops.append(
                TwinHop(
                    hop_number=th.hop_number,
                    name=hop_name,
                    ip=None,
                    hostname=None,
                    status="no reply",
                    measured_median_rtt_ms=None,
                    raw_delta_ms=None,
                    estimated_delay_ms=None,
                    negative_delta=False,
                    gap_before=False,
                    sim_hop=sim_hop,
                    measured_label="unavailable",
                    delay_label="unavailable",
                )
            )
            sim_hops.append(sim_hop)
            continue

        base = 0.0 if prev_median is None else prev_median
        raw_delta = (th.median_rtt_ms - base) / 2.0
        negative = raw_delta < 0.0
        if negative:
            has_negative = True
        est_delay = max(0.0, raw_delta)
        gap_before = saw_gap
        saw_gap = False
        prev_median = th.median_rtt_ms

        hop_label = th.hostname or th.ip or f"hop{th.hop_number}"
        hop_name = f"hop{th.hop_number}:{hop_label}"
        sim_hop = Hop(name=hop_name, delay_ms=est_delay, jitter_ms=0.0, loss_pct=0.0)
        twin_hops.append(
            TwinHop(
                hop_number=th.hop_number,
                name=hop_name,
                ip=th.ip,
                hostname=th.hostname,
                status="replied",
                measured_median_rtt_ms=th.median_rtt_ms,
                raw_delta_ms=raw_delta,
                estimated_delay_ms=est_delay,
                negative_delta=negative,
                gap_before=gap_before,
                sim_hop=sim_hop,
                measured_label="MEASURED",
                delay_label="ESTIMATED",
            )
        )
        sim_hops.append(sim_hop)

    predicted_rtt = 2.0 * sum(h.delay_ms for h in sim_hops)
    comparison = compare_predicted_vs_measured(predicted_rtt, measured_rtt_ms)

    return TwinModel(
        target=trace.target,
        hops=tuple(twin_hops),
        sim_hops=tuple(sim_hops),
        comparison=comparison,
        has_gaps=has_gaps,
        has_negative_deltas=has_negative,
        incomplete_trace=trace.incomplete,
        trace_status=trace.status,
        trace_message=trace.message,
    )


def run_what_if(
    twin: TwinModel,
    flow: Flow,
    *,
    hop_index: int,
    new_delay_ms: float | None = None,
    new_loss_pct: float | None = None,
    seed: int | None = 42,
    round_trip: bool = True,
    retransmit: bool = False,
    retransmit_timeout_ms: float = 1000.0,
    max_retries: int = 3,
) -> WhatIfResult:
    """Modify exactly one hop's delay or loss and compare before vs after with the same seed."""
    if hop_index < 0 or hop_index >= len(twin.sim_hops):
        raise IndexError(f"hop_index must be in 0..{len(twin.sim_hops) - 1}, got {hop_index}")
    if (new_delay_ms is None) == (new_loss_pct is None):
        raise ValueError("Specify exactly one of new_delay_ms or new_loss_pct.")

    target_hop = twin.sim_hops[hop_index]
    if new_delay_ms is not None:
        modified_hop = replace(target_hop, delay_ms=new_delay_ms)
        change_desc = f"delay_ms: {target_hop.delay_ms:.2f} -> {modified_hop.delay_ms:.2f}"
    else:
        assert new_loss_pct is not None
        modified_hop = replace(target_hop, loss_pct=new_loss_pct)
        change_desc = f"loss_pct: {target_hop.loss_pct:.2f}% -> {modified_hop.loss_pct:.2f}%"

    modified_path = list(twin.sim_hops)
    modified_path[hop_index] = modified_hop

    before = simulate_journeys(
        flow,
        twin.sim_hops,
        seed=seed,
        round_trip=round_trip,
        retransmit=retransmit,
        retransmit_timeout_ms=retransmit_timeout_ms,
        max_retries=max_retries,
    )
    after = simulate_journeys(
        flow,
        modified_path,
        seed=seed,
        round_trip=round_trip,
        retransmit=retransmit,
        retransmit_timeout_ms=retransmit_timeout_ms,
        max_retries=max_retries,
    )

    if before.summary.avg_rtt_ms is not None and after.summary.avg_rtt_ms is not None:
        delta_rtt: float | None = after.summary.avg_rtt_ms - before.summary.avg_rtt_ms
    else:
        delta_rtt = None

    return WhatIfResult(
        hop_index=hop_index,
        hop_name=target_hop.name,
        change_desc=change_desc,
        seed=seed,
        before=before,
        after=after,
        delta_avg_rtt_ms=delta_rtt,
        delta_delivered=after.summary.delivered - before.summary.delivered,
        delta_permanently_lost=after.summary.permanently_lost - before.summary.permanently_lost,
        delta_retries=after.summary.retries - before.summary.retries,
    )
