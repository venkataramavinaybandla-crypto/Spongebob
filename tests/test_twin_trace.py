# Role: Unit tests for Phase 2 real-network tracer using saved fixtures (no live network).
# Inputs: Saved tracert/traceroute text fixtures and mocked subprocess/PTR runners.
# Output: Pytest checks for parsing, silent hops, incomplete traces, safety, and missing tools.
# Threats: Accidental live network calls; all subprocess and DNS calls use mocks/fixtures.
# Stack: Python 3, pytest, spongebob.twin.trace.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from spongebob.twin import (
    build_trace_command,
    parse_traceroute_output,
    parse_tracert_output,
    trace_path,
    validate_trace_host,
)

FIXTURES = Path(__file__).parent / "fixtures"


def test_parse_tracert_fixture_and_silent_hop_never_packet_loss() -> None:
    raw = (FIXTURES / "tracert_sample.txt").read_text(encoding="utf-8")
    hops, dest_ip, reached = parse_tracert_output(raw, "example.test")

    assert dest_ip == "93.184.216.34"
    assert reached is True
    assert len(hops) == 6

    assert hops[0].hop_number == 1
    assert hops[0].ip == "192.168.1.1"
    assert hops[0].rtt_label == "MEASURED"
    assert hops[0].median_rtt_ms == pytest.approx(0.5)  # [0.5, 0.5, 1.0]

    assert hops[2].hop_number == 3
    assert hops[2].ip is None
    assert hops[2].status == "no reply"
    assert "loss" not in hops[2].status.lower()
    assert hops[2].median_rtt_ms is None
    assert hops[2].location == "unavailable"

    assert hops[5].ip == "93.184.216.34"
    assert hops[5].median_rtt_ms == pytest.approx(42.0)


def test_parse_traceroute_fixture_and_incomplete_detection() -> None:
    raw = (FIXTURES / "traceroute_sample.txt").read_text(encoding="utf-8")
    hops, dest_ip, reached = parse_traceroute_output(raw, "example.test")

    assert dest_ip == "93.184.216.34"
    assert reached is True
    assert len(hops) == 6
    assert hops[2].status == "no reply"
    assert hops[1].median_rtt_ms == pytest.approx(12.0)
    assert hops[5].median_rtt_ms == pytest.approx(41.0)

    # Incomplete trace (destination never reached)
    incomplete_raw = "\n".join(raw.splitlines()[:-1]) + "\n"
    ihops, _, ireached = parse_traceroute_output(incomplete_raw, "example.test")
    assert ireached is False
    assert len(ihops) == 5


def test_build_trace_command_and_host_validation() -> None:
    assert build_trace_command("example.com", platform="win32") == [
        "tracert", "-d", "-h", "30", "-w", "1000", "example.com"
    ]
    assert build_trace_command("example.com", platform="linux") == [
        "traceroute", "-n", "-m", "30", "-w", "1", "example.com"
    ]

    for bad in ("-n", "--help", "a.com;ls", "a.com b.com", "a.com,b.com", ""):
        with pytest.raises(ValueError):
            validate_trace_host(bad)


def test_trace_path_reverse_dns_missing_tool_and_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = (FIXTURES / "tracert_sample.txt").read_text(encoding="utf-8")

    def fake_runner(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert cmd[0] == "tracert"
        return subprocess.CompletedProcess(cmd, 0, stdout=raw, stderr="")

    res = trace_path(
        "example.test",
        platform="win32",
        runner=fake_runner,
        ptr_lookup=lambda ip, _t: f"ptr-{ip}" if ip == "192.168.1.1" else None,
    )
    assert res.status == "ok"
    assert res.reached_destination is True
    assert res.incomplete is False
    assert res.location == "unavailable"
    assert res.hops[0].hostname == "ptr-192.168.1.1"
    assert res.hops[1].hostname is None
    assert res.hops[2].status == "no reply"

    # Missing traceroute on Linux -> clean status="unavailable"
    monkeypatch.setattr("spongebob.twin.trace.shutil.which", lambda _tool: None)
    missing = trace_path("example.test", platform="linux")
    assert missing.status == "unavailable"
    assert "traceroute" in missing.message.lower()
    assert missing.incomplete is True

    # Timeout with partial output -> clean status="timeout", incomplete=True
    def slow_runner(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd, 1.0, output="\n".join(raw.splitlines()[:6]))

    timed_out = trace_path(
        "example.test",
        platform="win32",
        overall_timeout_s=1.0,
        runner=slow_runner,
        reverse_dns=False,
    )
    assert timed_out.status == "timeout"
    assert timed_out.incomplete is True
    assert timed_out.reached_destination is False
    assert len(timed_out.hops) == 3
    assert timed_out.hops[2].status == "no reply"
