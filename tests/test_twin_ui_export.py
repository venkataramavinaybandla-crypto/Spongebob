# Role: Tests for Phase 4 Network Twin TUI (80x24), CSV/HTML exports, XSS/formula safety, CLI.
# Inputs: Synthetic TwinModel/TraceResult with hostile XSS/formula strings and tmp_path exports.
# Output: Pytest checks for UI rendering, clicks, exports, escaping, offline HTML, and CLI demo.
# Threats: Unescaped HTML/CSV injection, broken 80x24 layout, hardcoded hex colors.
# Stack: Python 3, pytest, Textual pilot, spongebob.ui, spongebob.export, spongebob.twin.

from __future__ import annotations

import csv
import io
import re
from pathlib import Path

import pytest
from textual.widgets import Static

from spongebob.__main__ import main as cli_main
from spongebob.engine import Flow, simulate_journeys
from spongebob.export import export_twin_report, render_twin_csv, render_twin_html
from spongebob.twin import TraceHop, TraceResult, build_twin_from_trace, run_what_if
from spongebob.ui.app import SimulatorApp
from spongebob.ui.menu_screen import MenuScreen
from spongebob.ui.twin_screen import TwinScreen
from tests.conftest import wait_for_screen


def _hostile_twin():
    trace = TraceResult(
        target="<script>alert(1)</script>",
        resolved_ip="192.0.2.1",
        hops=(
            TraceHop(1, "192.168.1.1", "=SUM(1+1)", (1.0, 2.0, 3.0), 2.0, "replied"),
            TraceHop(2, None, None, (), None, "no reply"),
            TraceHop(3, "192.0.2.1", "<img src=x onerror=alert(1)>", (20.0, 22.0, 24.0), 22.0, "replied"),
        ),
        reached_destination=True,
        incomplete=False,
        platform="test",
        status="ok",
        message="ok",
    )
    return build_twin_from_trace(trace, measured_rtt_ms=25.0)


def test_twin_csv_formula_escaping_and_labels() -> None:
    twin = _hostile_twin()
    flow = Flow(packet_count=5, interval_ms=10.0, size_bytes=64)
    journey = simulate_journeys(flow, twin.sim_hops, seed=1)
    wi = run_what_if(twin, flow, hop_index=0, new_loss_pct=50.0, seed=1)

    csv_text = render_twin_csv(twin, journey, wi)
    rows = list(csv.reader(io.StringIO(csv_text)))
    assert rows[0][0] == "variant"
    assert any(r and r[0] == "baseline" and "SIMULATED" in r for r in rows)
    assert any("what_if" in (r[0] if r else "") for r in rows)

    # Hostname "=SUM(1+1)" must be formula-escaped with leading apostrophe
    hop_rows = [r for r in rows if r and r[0] == "hop"]
    assert hop_rows[0][4] == "'=SUM(1+1)"
    assert hop_rows[1][5] == "no reply"
    assert hop_rows[1][6] == "unavailable"
    assert hop_rows[1][12] == "unavailable"


def test_twin_html_offline_escaped_and_atomic_export(tmp_path: Path) -> None:
    twin = _hostile_twin()
    flow = Flow(packet_count=4, interval_ms=10.0, size_bytes=64)
    journey = simulate_journeys(flow, twin.sim_hops, seed=1)
    wi = run_what_if(twin, flow, hop_index=2, new_delay_ms=40.0, seed=1)

    doc = render_twin_html(twin, journey, wi)
    assert "<script>alert(1)</script>" not in doc
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in doc
    assert "<img src=x onerror=alert(1)>" not in doc
    assert "&lt;img src=x onerror=alert(1)&gt;" in doc
    assert "http://" not in doc and "https://" not in doc
    assert "MEASURED" in doc and "ESTIMATED" in doc and "SIMULATED" in doc
    assert "unavailable" in doc
    assert "no reply" in doc
    assert "What-If Comparison" in doc
    assert "<details>" in doc

    out = tmp_path / "twin.html"
    export_twin_report(doc, out, force=False)
    assert out.is_file()
    with pytest.raises(FileExistsError):
        export_twin_report(doc, out, force=False)


def test_twin_screen_no_hardcoded_hex() -> None:
    src = Path("spongebob", "ui", "twin_screen.py").read_text(encoding="utf-8")
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b", src)


@pytest.mark.asyncio
async def test_twin_screen_80x24_interactions_and_exports(tmp_path: Path) -> None:
    app = SimulatorApp()
    async with app.run_test(size=(80, 24)) as pilot:
        assert isinstance(app.screen, MenuScreen)
        await pilot.press("t")
        await wait_for_screen(pilot, app, TwinScreen)
        screen = app.screen
        assert isinstance(screen, TwinScreen)
        screen.export_dir = tmp_path

        banner = str(screen.query_one("#twin-banner", Static).render())
        assert "SIMULATED" in banner
        assert "calibrated from trace" in banner
        assert "unavailable" in banner

        # Verify literal bracket tags are preserved on Button labels (not stripped as markup)
        from textual.widgets import Button
        assert "[W] What-If" in screen.query_one("#btn-twin-whatif", Button).label.plain
        assert "[R] Retry" in screen.query_one("#btn-twin-retry", Button).label.plain
        assert "[C] CSV" in screen.query_one("#btn-twin-csv", Button).label.plain
        assert "[H] HTML" in screen.query_one("#btn-twin-html", Button).label.plain
        assert "[GAP]" in screen.query_one("#twin-hop-2", Button).label.plain

        # Click What-If to introduce 25% loss on hop 0, then click hop 0 to view lost packets
        await pilot.click("#btn-twin-whatif")
        await pilot.pause()
        await pilot.click("#twin-hop-0")
        await pilot.pause()
        hop_detail = str(screen.query_one("#twin-detail-text", Static).render())
        assert "Lost packets at hop" in hop_detail

        # Click packet 0 to inspect per-hop timeline
        await pilot.click("#twin-pkt-0")
        await pilot.pause()
        pkt_detail = str(screen.query_one("#twin-detail-text", Static).render())
        assert "PKT seq=0" in pkt_detail
        assert "arr=" in pkt_detail and "qw=" in pkt_detail and "ld=" in pkt_detail

        # Export CSV and HTML from UI
        await pilot.click("#btn-twin-csv")
        await pilot.click("#btn-twin-html")
        await pilot.pause()
        assert (tmp_path / "spongebob-twin.csv").is_file()
        assert (tmp_path / "spongebob-twin.html").is_file()

        # Esc returns to menu
        await pilot.press("escape")
        await wait_for_screen(pilot, app, MenuScreen)


def test_cli_twin_demo_and_exports(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    csv_out = tmp_path / "demo.csv"
    html_out = tmp_path / "demo.html"
    rc = cli_main(
        [
            "twin",
            "demo",
            "--packets",
            "10",
            "--what-if-hop",
            "2",
            "--what-if-loss",
            "30",
            "--retransmit",
            "--export-csv",
            str(csv_out),
            "--export-html",
            str(html_out),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "SIMULATED" in out
    assert "ESTIMATED" in out
    assert "MEASURED" in out
    assert "What-If" in out
    assert csv_out.is_file()
    assert html_out.is_file()


@pytest.mark.asyncio
async def test_incomplete_trace_shows_partial_path_and_not_comparable_in_ui_and_exports() -> None:
    inc_trace = TraceResult(
        target="partial.test",
        resolved_ip="192.0.2.99",
        hops=(
            TraceHop(1, "192.168.1.1", None, (2.0, 2.0, 2.0), 2.0, "replied"),
            TraceHop(2, "10.0.0.1", None, (12.0, 12.0, 12.0), 12.0, "replied"),
        ),
        reached_destination=False,
        incomplete=True,
        platform="test",
        status="incomplete",
        message="destination not reached",
    )
    twin = build_twin_from_trace(inc_trace, measured_rtt_ms=40.0)
    flow = Flow(packet_count=4, interval_ms=10.0, size_bytes=64)
    journey = simulate_journeys(flow, twin.sim_hops, seed=1)

    csv_text = render_twin_csv(twin, journey)
    assert "partial path" in csv_text
    assert "not comparable" in csv_text

    html_text = render_twin_html(twin, journey)
    assert "partial path" in html_text
    assert "not comparable" in html_text

    app = SimulatorApp()
    async with app.run_test(size=(80, 24)) as pilot:
        await app.push_screen(TwinScreen(twin=twin, flow=flow))
        await pilot.pause()
        banner = str(app.screen.query_one("#twin-banner", Static).render())
        assert "partial path" in banner
        assert "not comparable" in banner
