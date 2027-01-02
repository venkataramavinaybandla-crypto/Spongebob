# Role: Deterministic per-packet journey simulation with optional retransmissions (1-30 hops).
# Inputs: Flow, 1-30 Hop instances, RNG seed, round_trip flag, and retransmission options.
# Output: JourneyResult with per-attempt timelines, retry links, hop/direction stats, and summary.
# Threats: Unbounded hop/retry explosion; mitigated by strict 1-30 hop and 0-3 retry limits.
# Stack: Python 3 stdlib (dataclasses, heapq, math, random, typing), spongebob.engine.

from __future__ import annotations

import heapq
import math
import random
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from .models import DropReason, Flow, Hop
from .simulator import Simulator

Direction = Literal["outbound", "inbound"]
HopOutcome = Literal["forwarded", "dropped", "delivered"]
AttemptOutcome = Literal["delivered", "dropped"]

MIN_JOURNEY_HOPS = 1
MAX_JOURNEY_HOPS = 30
MAX_RETRIES_LIMIT = 3


@dataclass(frozen=True)
class PacketHopRecord:
    """Single hop traversal timing and outcome for one packet attempt."""

    hop_index: int
    hop_name: str
    direction: Direction
    arrival_ms: float
    queue_wait_ms: float
    link_delay_ms: float
    departure_ms: float
    outcome: HopOutcome
    drop_reason: DropReason | None = None


@dataclass(frozen=True)
class PacketJourney:
    """Complete simulated journey of one packet attempt (original or retry)."""

    seq: int
    attempt: int
    original_seq: int
    payload: str
    size_bytes: int
    send_time_ms: float
    outcome: AttemptOutcome
    drop_hop: str | None
    drop_direction: Direction | None
    drop_reason: DropReason | None
    hops: tuple[PacketHopRecord, ...]
    total_time_ms: float
    label: Literal["SIMULATED"] = "SIMULATED"


@dataclass(frozen=True)
class HopDirectionStats:
    """Per-hop, per-direction conservation counters (entered == dropped + forwarded)."""

    hop_index: int
    hop_name: str
    direction: Direction
    entered: int
    dropped: int
    forwarded: int


@dataclass(frozen=True)
class JourneySummary:
    """Aggregate summary for a packet journey simulation run."""

    hop_count: int
    original_packets: int
    retries: int
    delivered: int
    permanently_lost: int
    avg_rtt_ms: float | None
    per_hop_stats: tuple[HopDirectionStats, ...]
    label: Literal["SIMULATED"] = "SIMULATED"


@dataclass(frozen=True)
class JourneyResult:
    """Full output of simulate_journeys()."""

    journeys: tuple[PacketJourney, ...]
    summary: JourneySummary
    seed: int | None
    round_trip: bool
    retransmit: bool
    retransmit_timeout_ms: float
    max_retries: int
    label: Literal["SIMULATED"] = "SIMULATED"


@dataclass
class _AttemptState:
    seq: int
    attempt: int
    send_time_ms: float
    size_bytes: int
    payload: str
    records: list[PacketHopRecord]
    outcome: AttemptOutcome = "dropped"
    drop_hop: str | None = None
    drop_direction: Direction | None = None
    drop_reason: DropReason | None = None
    end_time_ms: float = 0.0


def _validate_journey_params(
    hops: list[Hop],
    flow: Flow,
    retransmit: bool,
    retransmit_timeout_ms: float,
    max_retries: int,
) -> None:
    if len(hops) < MIN_JOURNEY_HOPS or len(hops) > MAX_JOURNEY_HOPS:
        raise ValueError(
            f"path must contain between {MIN_JOURNEY_HOPS} and {MAX_JOURNEY_HOPS} hops, got {len(hops)}"
        )
    for hop in hops:
        if not isinstance(hop, Hop):
            raise TypeError(f"path elements must be Hop instances, got {type(hop).__name__}")
    if not isinstance(flow, Flow):
        raise TypeError(f"flow must be a Flow instance, got {type(flow).__name__}")
    if not isinstance(retransmit, bool):
        raise TypeError(f"retransmit must be a bool, got {type(retransmit).__name__}")
    if isinstance(retransmit_timeout_ms, bool) or not isinstance(
        retransmit_timeout_ms, (int, float)
    ):
        raise TypeError("retransmit_timeout_ms must be a finite positive number")
    if not math.isfinite(float(retransmit_timeout_ms)) or float(retransmit_timeout_ms) <= 0.0:
        raise ValueError(
            f"retransmit_timeout_ms must be > 0, got {retransmit_timeout_ms}"
        )
    if isinstance(max_retries, bool) or not isinstance(max_retries, int):
        raise TypeError(f"max_retries must be an integer, got {type(max_retries).__name__}")
    if max_retries < 0 or max_retries > MAX_RETRIES_LIMIT:
        raise ValueError(
            f"max_retries must be between 0 and {MAX_RETRIES_LIMIT}, got {max_retries}"
        )


def simulate_journeys(
    flow: Flow,
    path: Iterable[Hop],
    *,
    seed: int | None = None,
    round_trip: bool = True,
    retransmit: bool = False,
    retransmit_timeout_ms: float = 1000.0,
    max_retries: int = 3,
) -> JourneyResult:
    """Simulate per-packet journeys across 1-30 hops with optional retransmissions.

    Reuses Simulator's delay and loss models without modifying Simulator.run().
    """
    hops = list(path)
    _validate_journey_params(hops, flow, retransmit, retransmit_timeout_ms, max_retries)
    timeout_ms = float(retransmit_timeout_ms)
    sim = Simulator(path=hops, seed=seed)
    rng = random.Random(seed)
    num_hops = len(hops)

    directions: tuple[Direction, ...] = ("outbound", "inbound") if round_trip else ("outbound",)
    # Independent Markov state and queue state per (hop_index, direction)
    in_good_state: dict[Direction, list[bool]] = {
        d: [True] * num_hops for d in directions
    }
    link_free_time: dict[Direction, list[float]] = {
        d: [0.0] * num_hops for d in directions
    }
    queued_finish_times: dict[Direction, list[deque[float]]] = {
        d: [deque() for _ in range(num_hops)] for d in directions
    }

    entered: dict[tuple[int, Direction], int] = {
        (i, d): 0 for d in directions for i in range(num_hops)
    }
    dropped: dict[tuple[int, Direction], int] = {
        (i, d): 0 for d in directions for i in range(num_hops)
    }
    forwarded: dict[tuple[int, Direction], int] = {
        (i, d): 0 for d in directions for i in range(num_hops)
    }

    # Heap items: (time_ms, order, action, state, direction, hop_index, arrival_ms, queue_wait_ms, link_delay_ms)
    queue: list[
        tuple[float, int, Literal["arrive", "finish"], _AttemptState, Direction, int, float, float, float]
    ] = []
    order = 0
    attempts: list[_AttemptState] = []
    delivered_originals: set[int] = set()
    retries = 0

    def _schedule_attempt(seq: int, attempt_num: int, send_time_ms: float) -> None:
        nonlocal order
        state = _AttemptState(
            seq=seq,
            attempt=attempt_num,
            send_time_ms=send_time_ms,
            size_bytes=flow.size_bytes,
            payload=f"TEST-{seq:04d}-A{attempt_num}",
            records=[],
            end_time_ms=send_time_ms,
        )
        attempts.append(state)
        heapq.heappush(queue, (send_time_ms, order, "arrive", state, "outbound", 0, send_time_ms, 0.0, 0.0))
        order += 1

    for seq in range(flow.packet_count):
        _schedule_attempt(seq, 1, seq * flow.interval_ms)

    def _on_drop(state: _AttemptState, direction: Direction, hop_idx: int, time_ms: float, reason: DropReason) -> None:
        nonlocal retries
        hop = hops[hop_idx]
        dropped[(hop_idx, direction)] += 1
        state.records.append(
            PacketHopRecord(
                hop_index=hop_idx,
                hop_name=hop.name,
                direction=direction,
                arrival_ms=time_ms,
                queue_wait_ms=0.0,
                link_delay_ms=0.0,
                departure_ms=time_ms,
                outcome="dropped",
                drop_reason=reason,
            )
        )
        state.outcome = "dropped"
        state.drop_hop = hop.name
        state.drop_direction = direction
        state.drop_reason = reason
        state.end_time_ms = time_ms

        if retransmit and state.attempt <= max_retries:
            retries += 1
            _schedule_attempt(state.seq, state.attempt + 1, state.send_time_ms + timeout_ms)

    while queue:
        time_ms, _, action, state, direction, hop_idx, arrival_ms, q_wait_ms, link_delay_ms = heapq.heappop(queue)

        if action == "arrive":
            hop = hops[hop_idx]
            entered[(hop_idx, direction)] += 1

            drop_reason = sim._check_loss(hop, hop_idx, in_good_state[direction], rng)
            if drop_reason is not None:
                _on_drop(state, direction, hop_idx, time_ms, drop_reason)
                continue

            if hop.bandwidth_kbps is not None:
                hop_queue = queued_finish_times[direction][hop_idx]
                while hop_queue and hop_queue[0] <= time_ms:
                    hop_queue.popleft()
                depth = len(hop_queue)
                if hop.queue_limit_packets is not None and depth >= hop.queue_limit_packets:
                    _on_drop(state, direction, hop_idx, time_ms, "queue_full")
                    continue
                tx_time_ms = (state.size_bytes * 8.0) / hop.bandwidth_kbps
                start_tx = max(time_ms, link_free_time[direction][hop_idx])
                finish_tx = start_tx + tx_time_ms
                link_free_time[direction][hop_idx] = finish_tx
                hop_queue.append(finish_tx)
                queue_wait = start_tx - time_ms
                link_delay = tx_time_ms + sim._sample_hop_delay(hop, rng)
            else:
                queue_wait = 0.0
                link_delay = sim._sample_hop_delay(hop, rng)

            departure = time_ms + queue_wait + link_delay
            heapq.heappush(
                queue,
                (departure, order, "finish", state, direction, hop_idx, time_ms, queue_wait, link_delay),
            )
            order += 1

        else:  # "finish"
            hop = hops[hop_idx]
            forwarded[(hop_idx, direction)] += 1

            if direction == "outbound":
                if hop_idx < num_hops - 1:
                    hop_outcome: HopOutcome = "forwarded"
                    next_dir: Direction | None = "outbound"
                    next_idx = hop_idx + 1
                elif round_trip:
                    hop_outcome = "forwarded"
                    next_dir = "inbound"
                    next_idx = num_hops - 1
                else:
                    hop_outcome = "delivered"
                    next_dir = None
                    next_idx = -1
            else:
                if hop_idx > 0:
                    hop_outcome = "forwarded"
                    next_dir = "inbound"
                    next_idx = hop_idx - 1
                else:
                    hop_outcome = "delivered"
                    next_dir = None
                    next_idx = -1

            state.records.append(
                PacketHopRecord(
                    hop_index=hop_idx,
                    hop_name=hop.name,
                    direction=direction,
                    arrival_ms=arrival_ms,
                    queue_wait_ms=q_wait_ms,
                    link_delay_ms=link_delay_ms,
                    departure_ms=time_ms,
                    outcome=hop_outcome,
                    drop_reason=None,
                )
            )

            if next_dir is None:
                state.outcome = "delivered"
                state.end_time_ms = time_ms
                delivered_originals.add(state.seq)
            else:
                heapq.heappush(
                    queue,
                    (time_ms, order, "arrive", state, next_dir, next_idx, time_ms, 0.0, 0.0),
                )
                order += 1

    attempts.sort(key=lambda a: (a.seq, a.attempt))
    journeys = tuple(
        PacketJourney(
            seq=a.seq,
            attempt=a.attempt,
            original_seq=a.seq,
            payload=a.payload,
            size_bytes=a.size_bytes,
            send_time_ms=a.send_time_ms,
            outcome=a.outcome,
            drop_hop=a.drop_hop,
            drop_direction=a.drop_direction,
            drop_reason=a.drop_reason,
            hops=tuple(a.records),
            total_time_ms=a.end_time_ms - a.send_time_ms,
        )
        for a in attempts
    )

    per_hop_stats = tuple(
        HopDirectionStats(
            hop_index=i,
            hop_name=hops[i].name,
            direction=d,
            entered=entered[(i, d)],
            dropped=dropped[(i, d)],
            forwarded=forwarded[(i, d)],
        )
        for d in directions
        for i in (range(num_hops) if d == "outbound" else range(num_hops - 1, -1, -1))
    )

    delivered_times = [j.total_time_ms for j in journeys if j.outcome == "delivered"]
    avg_rtt = (sum(delivered_times) / len(delivered_times)) if delivered_times else None
    delivered_count = len(delivered_originals)
    permanently_lost = flow.packet_count - delivered_count

    summary = JourneySummary(
        hop_count=num_hops,
        original_packets=flow.packet_count,
        retries=retries,
        delivered=delivered_count,
        permanently_lost=permanently_lost,
        avg_rtt_ms=avg_rtt,
        per_hop_stats=per_hop_stats,
    )

    return JourneyResult(
        journeys=journeys,
        summary=summary,
        seed=seed,
        round_trip=round_trip,
        retransmit=retransmit,
        retransmit_timeout_ms=timeout_ms,
        max_retries=max_retries,
    )
