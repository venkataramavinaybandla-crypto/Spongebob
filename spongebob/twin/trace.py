# Role: Real-network hop tracing via tracert (Windows) and traceroute (Linux) with parsers.
# Inputs: Target host string, hop limit (1-30), per-hop and overall timeouts, optional reverse DNS.
# Output: TraceResult with TraceHop records labeled MEASURED, silent hops as "no reply".
# Threats: Command/flag injection, hung subprocesses, external geolocation leaks; no shell=True.
# Stack: Python 3 stdlib (asyncio, dataclasses, re, shutil, statistics, subprocess, sys), probes.

from __future__ import annotations

import asyncio
import ipaddress
import re
import shutil
import statistics
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from spongebob.diagnose.models import validate_target
from spongebob.diagnose.probes import resolve_ip, resolve_ptr

MAX_TRACE_HOPS = 30
TraceStatus = Literal["ok", "incomplete", "unavailable", "timeout", "error"]
HopStatus = Literal["replied", "no reply"]

_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_IPV6_RE = re.compile(r"\b(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}\b")
_WIN_LINE_RE = re.compile(r"^\s*(\d{1,2})\s+(.+?)\s*$")
_WIN_RTT_RE = re.compile(r"(?:(<\s*1)|(\d+(?:\.\d+)?))\s*ms", re.IGNORECASE)
_LIN_RTT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*ms", re.IGNORECASE)
_WIN_HEADER_TARGET_RE = re.compile(r"\[([^\]]+)\]")


@dataclass(frozen=True)
class TraceHop:
    """Single hop observed during a traceroute/tracert execution."""

    hop_number: int
    ip: str | None
    hostname: str | None
    rtt_samples_ms: tuple[float, ...]
    median_rtt_ms: float | None
    status: HopStatus
    rtt_label: Literal["MEASURED"] = "MEASURED"
    location: Literal["unavailable"] = "unavailable"


@dataclass(frozen=True)
class TraceResult:
    """Structured result of tracing a real path (never labels silent hops as packet loss)."""

    target: str
    resolved_ip: str | None
    hops: tuple[TraceHop, ...]
    reached_destination: bool
    incomplete: bool
    platform: str
    status: TraceStatus
    message: str
    raw_output: str = ""
    location: Literal["unavailable"] = "unavailable"


def validate_trace_host(host: str) -> str:
    """Validate a single trace destination and reject leading-dash flag injection."""
    cleaned = validate_target(host, "host")
    if cleaned.startswith("-"):
        raise ValueError("host must not start with '-'")
    if any(ch in cleaned for ch in (";", "&", "|", "`", "$", "\n", "\r")):
        raise ValueError("host contains disallowed shell characters")
    return cleaned


def _extract_ip(text: str) -> str | None:
    for pattern in (_IPV4_RE, _IPV6_RE):
        for match in pattern.finditer(text):
            candidate = match.group(0)
            try:
                ipaddress.ip_address(candidate)
                return candidate
            except ValueError:
                continue
    return None


def _is_ip_literal(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def _compute_median(samples: list[float]) -> float | None:
    return float(statistics.median(samples)) if samples else None


def parse_tracert_output(
    text: str,
    target: str,
    resolved_ip: str | None = None,
) -> tuple[tuple[TraceHop, ...], str | None, bool]:
    """Parse Windows `tracert -d` output into TraceHop records."""
    hops: list[TraceHop] = []
    header_ip = resolved_ip
    in_table = False

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        lower = stripped.lower()
        if lower.startswith("tracing route to"):
            in_table = True
            if header_ip is None:
                m = _WIN_HEADER_TARGET_RE.search(stripped)
                if m and _is_ip_literal(m.group(1)):
                    header_ip = m.group(1)
                else:
                    header_ip = _extract_ip(stripped)
            continue
        if lower.startswith("over a maximum of"):
            in_table = True
            continue
        if lower.startswith("trace complete"):
            break

        m_hop = _WIN_LINE_RE.match(line)
        if not m_hop:
            continue
        if not in_table and "ms" not in lower and "*" not in stripped:
            continue

        hop_num = int(m_hop.group(1))
        if hop_num < 1 or hop_num > MAX_TRACE_HOPS:
            continue
        rest = m_hop.group(2)

        ip = _extract_ip(rest)
        rtts: list[float] = []
        for rm in _WIN_RTT_RE.finditer(rest):
            if rm.group(1):
                rtts.append(0.5)  # "<1 ms" bounded midpoint estimate
            else:
                rtts.append(float(rm.group(2)))

        if ip is None and ("request timed out" in lower or "*" in rest):
            hops.append(
                TraceHop(
                    hop_number=hop_num,
                    ip=None,
                    hostname=None,
                    rtt_samples_ms=(),
                    median_rtt_ms=None,
                    status="no reply",
                )
            )
        elif ip is not None:
            hops.append(
                TraceHop(
                    hop_number=hop_num,
                    ip=ip,
                    hostname=None,
                    rtt_samples_ms=tuple(rtts),
                    median_rtt_ms=_compute_median(rtts),
                    status="replied",
                )
            )

    if header_ip is None and _is_ip_literal(target):
        header_ip = target
    reached = bool(header_ip and hops and hops[-1].ip == header_ip)
    return tuple(hops), header_ip, reached


def parse_traceroute_output(
    text: str,
    target: str,
    resolved_ip: str | None = None,
) -> tuple[tuple[TraceHop, ...], str | None, bool]:
    """Parse Linux `traceroute -n` output into TraceHop records."""
    hops: list[TraceHop] = []
    header_ip = resolved_ip

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        lower = stripped.lower()
        if lower.startswith("traceroute to"):
            if header_ip is None:
                m = re.search(r"\(([^)]+)\)", stripped)
                if m and _is_ip_literal(m.group(1)):
                    header_ip = m.group(1)
                else:
                    header_ip = _extract_ip(stripped)
            continue

        m_hop = _WIN_LINE_RE.match(line)
        if not m_hop:
            continue
        hop_num = int(m_hop.group(1))
        if hop_num < 1 or hop_num > MAX_TRACE_HOPS:
            continue
        rest = m_hop.group(2)

        ip = _extract_ip(rest)
        rtts = [float(rm.group(1)) for rm in _LIN_RTT_RE.finditer(rest)]

        if ip is None and "*" in rest:
            hops.append(
                TraceHop(
                    hop_number=hop_num,
                    ip=None,
                    hostname=None,
                    rtt_samples_ms=(),
                    median_rtt_ms=None,
                    status="no reply",
                )
            )
        elif ip is not None:
            hops.append(
                TraceHop(
                    hop_number=hop_num,
                    ip=ip,
                    hostname=None,
                    rtt_samples_ms=tuple(rtts),
                    median_rtt_ms=_compute_median(rtts),
                    status="replied",
                )
            )

    if header_ip is None and _is_ip_literal(target):
        header_ip = target
    reached = bool(header_ip and hops and hops[-1].ip == header_ip)
    return tuple(hops), header_ip, reached


def build_trace_command(
    host: str,
    *,
    platform: str | None = None,
    max_hops: int = MAX_TRACE_HOPS,
    hop_timeout_ms: int = 1000,
) -> list[str]:
    """Build argument list (never shell=True) for the current OS tracer."""
    clean_host = validate_trace_host(host)
    if max_hops < 1 or max_hops > MAX_TRACE_HOPS:
        raise ValueError(f"max_hops must be between 1 and {MAX_TRACE_HOPS}, got {max_hops}")
    if hop_timeout_ms < 100 or hop_timeout_ms > 5000:
        raise ValueError(f"hop_timeout_ms must be between 100 and 5000, got {hop_timeout_ms}")

    plat = sys.platform if platform is None else platform
    if plat == "win32":
        return ["tracert", "-d", "-h", str(max_hops), "-w", str(hop_timeout_ms), clean_host]
    wait_s = max(1, round(hop_timeout_ms / 1000.0))
    return ["traceroute", "-n", "-m", str(max_hops), "-w", str(wait_s), clean_host]


def attach_reverse_dns(
    hops: tuple[TraceHop, ...],
    *,
    timeout_ms: float = 500.0,
    ptr_lookup: Callable[[str, float], str | None] | None = None,
) -> tuple[TraceHop, ...]:
    """Attach reverse DNS hostnames to replying hops with bounded per-IP timeout."""
    if ptr_lookup is None:
        async def _resolve_all() -> list[str | None]:
            tasks = [
                resolve_ptr(h.ip, timeout_ms=timeout_ms) if h.ip else asyncio.sleep(0, result=None)
                for h in hops
            ]
            return list(await asyncio.gather(*tasks))

        names = asyncio.run(_resolve_all())
    else:
        names = [ptr_lookup(h.ip, timeout_ms) if h.ip else None for h in hops]

    updated: list[TraceHop] = []
    for hop, name in zip(hops, names):
        updated.append(
            TraceHop(
                hop_number=hop.hop_number,
                ip=hop.ip,
                hostname=name,
                rtt_samples_ms=hop.rtt_samples_ms,
                median_rtt_ms=hop.median_rtt_ms,
                status=hop.status,
                rtt_label=hop.rtt_label,
                location="unavailable",
            )
        )
    return tuple(updated)


def trace_path(
    host: str,
    *,
    max_hops: int = MAX_TRACE_HOPS,
    hop_timeout_ms: int = 1000,
    overall_timeout_s: float = 35.0,
    reverse_dns: bool = True,
    dns_timeout_ms: float = 500.0,
    platform: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    ptr_lookup: Callable[[str, float], str | None] | None = None,
) -> TraceResult:
    """Run tracert/traceroute using argument lists with an overall timeout."""
    clean_host = validate_trace_host(host)
    plat = sys.platform if platform is None else platform
    cmd = build_trace_command(
        clean_host,
        platform=plat,
        max_hops=max_hops,
        hop_timeout_ms=hop_timeout_ms,
    )
    tool = cmd[0]

    if runner is None and shutil.which(tool) is None:
        return TraceResult(
            target=clean_host,
            resolved_ip=None,
            hops=(),
            reached_destination=False,
            incomplete=True,
            platform=plat,
            status="unavailable",
            message=f"{tool} is not installed or not on PATH.",
        )

    exec_fn = subprocess.run if runner is None else runner
    try:
        proc = exec_fn(
            cmd,
            capture_output=True,
            text=True,
            timeout=overall_timeout_s,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        raw = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    except subprocess.TimeoutExpired as exc:
        partial_out = exc.stdout if isinstance(exc.stdout, str) else ""
        parser = parse_tracert_output if plat == "win32" else parse_traceroute_output
        hops, header_ip, reached = parser(partial_out, clean_host, None)
        if reverse_dns and hops:
            hops = attach_reverse_dns(hops, timeout_ms=dns_timeout_ms, ptr_lookup=ptr_lookup)
        return TraceResult(
            target=clean_host,
            resolved_ip=header_ip,
            hops=hops,
            reached_destination=reached,
            incomplete=not reached,
            platform=plat,
            status="timeout",
            message=f"Trace exceeded overall timeout ({overall_timeout_s:.1f}s).",
            raw_output=partial_out,
        )
    except (FileNotFoundError, OSError) as exc:
        return TraceResult(
            target=clean_host,
            resolved_ip=None,
            hops=(),
            reached_destination=False,
            incomplete=True,
            platform=plat,
            status="unavailable" if isinstance(exc, FileNotFoundError) else "error",
            message=str(exc),
        )

    target_ip = clean_host if _is_ip_literal(clean_host) else None
    if target_ip is None and runner is None:
        target_ip = asyncio.run(resolve_ip(clean_host, timeout_ms=dns_timeout_ms))

    parser = parse_tracert_output if plat == "win32" else parse_traceroute_output
    hops, header_ip, reached = parser(raw, clean_host, target_ip)
    if reverse_dns and hops:
        hops = attach_reverse_dns(hops, timeout_ms=dns_timeout_ms, ptr_lookup=ptr_lookup)

    status: TraceStatus = "ok" if reached else "incomplete"
    msg = (
        f"Reached {header_ip or clean_host} in {len(hops)} hops."
        if reached
        else f"Trace incomplete: destination {header_ip or clean_host} not reached."
    )
    return TraceResult(
        target=clean_host,
        resolved_ip=header_ip,
        hops=hops,
        reached_destination=reached,
        incomplete=not reached,
        platform=plat,
        status=status,
        message=msg,
        raw_output=raw,
    )
