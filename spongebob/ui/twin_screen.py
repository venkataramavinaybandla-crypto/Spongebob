# Role: Terminal UI screen for Network Twin (funnel, lost packets, packet timeline, what-if).
# Inputs: TwinModel, Flow, RNG seed, optional export directory callback.
# Output: Interactive Textual screen usable at 80x24 with CSV/HTML export and Esc return.
# Threats: Terminal overflow at 80x24 or hardcoded theme colors; uses scrollable panes and theme.*.
# Stack: Python 3, Textual, spongebob.engine, spongebob.twin, spongebob.export, spongebob.ui.theme.

from __future__ import annotations

from pathlib import Path

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.screen import Screen
from textual.widgets import Button, Footer, Static

from spongebob.engine import Flow, JourneyResult, PacketJourney, simulate_journeys
from spongebob.export.twin_export import (
    export_twin_report,
    render_twin_csv,
    render_twin_html,
)
from spongebob.twin.model import TwinModel, WhatIfResult, run_what_if
from spongebob.ui import theme


class TwinScreen(Screen[None]):
    """Interactive Network Twin view compatible with 80x24 terminals."""

    BINDINGS = [
        Binding("escape", "go_back", "Back"),
        Binding("w", "toggle_what_if", "What-If"),
        Binding("r", "toggle_retransmit", "Retries"),
        Binding("c", "export_csv", "CSV"),
        Binding("h", "export_html", "HTML"),
    ]

    CSS = f"""
    TwinScreen {{
        layout: vertical;
        background: {theme.BG};
        color: {theme.CREAM};
    }}
    #twin-banner {{
        height: auto;
        padding: 0 1;
        background: {theme.BANNER_BLUE};
        color: {theme.CREAM};
        border-bottom: solid {theme.SIGNAL_GREEN};
    }}
    #twin-main {{
        layout: horizontal;
        height: 1fr;
    }}
    #twin-hops-pane {{
        width: 48%;
        height: 1fr;
        border-right: solid {theme.SIGNAL_GREEN};
        padding: 0 1;
    }}
    #twin-right-pane {{
        width: 52%;
        height: 1fr;
        padding: 0 1;
    }}
    #twin-detail {{
        height: 48%;
        border-bottom: solid {theme.TEAL_DARK};
        overflow-y: auto;
    }}
    #twin-packets-pane {{
        height: 52%;
    }}
    .twin-row {{
        width: 100%;
        height: 1;
        min-height: 1;
        border: none;
        padding: 0;
        content-align: left middle;
        background: {theme.BG};
        color: {theme.CREAM};
    }}
    .twin-row:focus {{
        background: {theme.BANNER_BLUE};
        color: {theme.CREAM};
        text-style: bold;
    }}
    #twin-actions {{
        height: 2;
        layout: horizontal;
        background: {theme.BG};
        border-top: solid {theme.SIGNAL_GREEN};
        padding: 0 1;
    }}
    .twin-act {{
        width: auto;
        min-width: 1;
        height: 1;
        min-height: 1;
        border: none;
        margin-right: 1;
        padding: 0 1;
        background: {theme.BG};
        color: {theme.SIGNAL_GREEN};
    }}
    .twin-act:focus {{
        background: {theme.BANNER_BLUE};
        color: {theme.CREAM};
    }}
    #twin-msg {{
        width: 1fr;
        height: 1;
        color: {theme.WARN_AMBER};
    }}
    """

    def __init__(
        self,
        twin: TwinModel,
        flow: Flow | None = None,
        seed: int = 42,
        retransmit: bool = False,
        export_dir: Path | None = None,
    ) -> None:
        super().__init__()
        self.twin = twin
        self.flow = flow if flow is not None else Flow(packet_count=20, interval_ms=10.0, size_bytes=64)
        self.seed = seed
        self.retransmit = retransmit
        self.export_dir = export_dir if export_dir is not None else Path.cwd()
        self.selected_hop_index: int = 0
        self.what_if: WhatIfResult | None = None
        self.journey: JourneyResult = simulate_journeys(
            self.flow,
            self.twin.sim_hops,
            seed=self.seed,
            round_trip=True,
            retransmit=self.retransmit,
        )
        self._status_note = ""

    def compose(self) -> ComposeResult:
        yield theme.make_top_title("NETWORK TWIN")
        yield theme.RedTopRule(classes="red-rule")
        yield Static("", id="twin-banner", markup=False)
        with Horizontal(id="twin-main"):
            with VerticalScroll(id="twin-hops-pane"):
                yield Static("HOP FUNNEL [E/D/F] (click hop)", classes="box-title", markup=False)
                for idx, th in enumerate(self.twin.hops):
                    yield Button("", id=f"twin-hop-{idx}", classes="twin-row")
            with Vertical(id="twin-right-pane"):
                with VerticalScroll(id="twin-detail"):
                    yield Static("Select a hop or packet.", id="twin-detail-text", markup=False)
                with VerticalScroll(id="twin-packets-pane"):
                    yield Static("PACKETS [SIMULATED] (click)", classes="box-title", markup=False)
                    for p_idx, j in enumerate(self.journey.journeys):
                        yield Button("", id=f"twin-pkt-{p_idx}", classes="twin-row")
        with Horizontal(id="twin-actions"):
            yield Button(Content("[W] What-If"), id="btn-twin-whatif", classes="twin-act")
            yield Button(Content("[R] Retry"), id="btn-twin-retry", classes="twin-act")
            yield Button(Content("[C] CSV"), id="btn-twin-csv", classes="twin-act")
            yield Button(Content("[H] HTML"), id="btn-twin-html", classes="twin-act")
            yield Static("", id="twin-msg", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self._refresh_all()
        if self.twin.hops:
            self._show_hop_drops(0)

    def _current_journey(self) -> JourneyResult:
        return self.what_if.after if self.what_if is not None else self.journey

    def _refresh_all(self) -> None:
        run = self._current_journey()
        s = run.summary
        cmp = self.twin.comparison
        meas = f"{cmp.measured_rtt_ms:.1f}" if cmp.measured_rtt_ms is not None else "unavailable"
        err = (
            "not comparable"
            if cmp.error_label == "not comparable"
            else (f"{cmp.error_pct:+.1f}%" if cmp.error_pct is not None else "unavailable")
        )
        wi_tag = f" | WI:{self.what_if.change_desc}" if self.what_if is not None else ""
        rt_tag = "ON" if self.retransmit else "OFF"
        inc_tag = " [INCOMPLETE]" if self.twin.estimate_incomplete else ""
        banner = (
            f"{self.twin.target} | hops={s.hop_count} orig={s.original_packets} "
            f"ret={s.retries} del={s.delivered} lost={s.permanently_lost} [SIMULATED]{inc_tag}\n"
            f"pred={cmp.predicted_rtt_ms:.1f}ms[{cmp.predicted_label}] "
            f"meas={meas}[{cmp.measured_label}] err={err} retry={rt_tag}{wi_tag}"
        )
        self.query_one("#twin-banner", Static).update(banner)

        stats_map = {(st.hop_index, st.direction): st for st in s.per_hop_stats}
        for idx, th in enumerate(self.twin.hops):
            out_st = stats_map.get((idx, "outbound"))
            edf = f"{out_st.entered}/{out_st.dropped}/{out_st.forwarded}" if out_st else "0/0/0"
            flag = " [GAP]" if th.status == "no reply" else (" [NEG]" if th.negative_delta else "")
            d_txt = f"{th.estimated_delay_ms:.1f}ms" if th.estimated_delay_ms is not None else "no reply"
            label = f"{th.hop_number}.{(th.ip or 'no-reply')[:15]} {d_txt} {edf}{flag}"
            self.query_one(f"#twin-hop-{idx}", Button).label = Content(label)

        self._refresh_packet_buttons(run)
        self.query_one("#twin-msg", Static).update(self._status_note)

    def _refresh_packet_buttons(self, run: JourneyResult) -> None:
        pane = self.query_one("#twin-packets-pane", VerticalScroll)
        existing = list(pane.query("Button.twin-row"))
        needed = len(run.journeys)
        for btn in existing[needed:]:
            btn.remove()
        for p_idx, j in enumerate(run.journeys):
            tag = "OK" if j.outcome == "delivered" else f"DROP@{j.drop_hop or '?'}"
            label = f"#{j.seq} A{j.attempt} {tag} {j.total_time_ms:.1f}ms"
            if p_idx < len(existing):
                existing[p_idx].label = Content(label)
            else:
                pane.mount(Button(Content(label), id=f"twin-pkt-{p_idx}", classes="twin-row"))

    def _show_hop_drops(self, hop_idx: int) -> None:
        self.selected_hop_index = hop_idx
        th = self.twin.hops[hop_idx]
        run = self._current_journey()
        drops = [j for j in run.journeys if j.drop_hop == th.name]
        lines = [
            f"HOP {th.hop_number}: {th.ip or 'no reply'} ({th.hostname or 'unavailable'})",
            f"status={th.status} loc={th.location} "
            f"delay={'unavailable' if th.estimated_delay_ms is None else f'{th.estimated_delay_ms:.2f}ms [EST]'}",
        ]
        if th.gap_before:
            lines.append("FLAG: gap before this hop")
        if th.negative_delta:
            lines.append(f"FLAG: negative delta ({th.raw_delta_ms:.2f}ms) clamped to 0")
        lines.append(f"Lost packets at hop ({len(drops)}) [SIMULATED]:")
        if not drops:
            lines.append("  none")
        else:
            for j in drops[:20]:
                lines.append(
                    f"  seq={j.seq} A{j.attempt} {j.drop_direction} "
                    f"{j.drop_reason} {j.payload}"
                )
        self.query_one("#twin-detail-text", Static).update("\n".join(lines))

    def _show_packet_timeline(self, pkt: PacketJourney) -> None:
        retry_info = f" (retry of #{pkt.original_seq})" if pkt.attempt > 1 else ""
        lines = [
            f"PKT seq={pkt.seq} A{pkt.attempt}{retry_info} [SIMULATED]",
            f"payload={pkt.payload} size={pkt.size_bytes}B send={pkt.send_time_ms:.2f}ms",
            f"outcome={pkt.outcome} total={pkt.total_time_ms:.2f}ms",
        ]
        if pkt.drop_hop:
            lines.append(f"dropped={pkt.drop_hop} ({pkt.drop_direction}, {pkt.drop_reason})")
        for h in pkt.hops:
            lines.append(
                f"  {h.direction[:3]} h{h.hop_index + 1}: "
                f"arr={h.arrival_ms:.1f} qw={h.queue_wait_ms:.1f} "
                f"ld={h.link_delay_ms:.1f} dep={h.departure_ms:.1f} {h.outcome}"
            )
        self.query_one("#twin-detail-text", Static).update("\n".join(lines))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid.startswith("twin-hop-"):
            idx = int(bid.removeprefix("twin-hop-"))
            self._show_hop_drops(idx)
        elif bid.startswith("twin-pkt-"):
            idx = int(bid.removeprefix("twin-pkt-"))
            run = self._current_journey()
            if 0 <= idx < len(run.journeys):
                self._show_packet_timeline(run.journeys[idx])
        elif bid == "btn-twin-whatif":
            self.action_toggle_what_if()
        elif bid == "btn-twin-retry":
            self.action_toggle_retransmit()
        elif bid == "btn-twin-csv":
            self.action_export_csv()
        elif bid == "btn-twin-html":
            self.action_export_html()

    def action_toggle_what_if(self) -> None:
        if self.what_if is not None:
            self.what_if = None
            self._status_note = "What-If cleared."
        else:
            idx = min(self.selected_hop_index, len(self.twin.sim_hops) - 1)
            self.what_if = run_what_if(
                self.twin,
                self.flow,
                hop_index=idx,
                new_loss_pct=25.0,
                seed=self.seed,
                retransmit=self.retransmit,
            )
            self._status_note = f"What-If: h{idx + 1} loss=25%"
        self._refresh_all()
        self._show_hop_drops(self.selected_hop_index)

    def action_toggle_retransmit(self) -> None:
        self.retransmit = not self.retransmit
        self.what_if = None
        self.journey = simulate_journeys(
            self.flow,
            self.twin.sim_hops,
            seed=self.seed,
            round_trip=True,
            retransmit=self.retransmit,
        )
        self._status_note = f"Retries {'ON' if self.retransmit else 'OFF'}"
        self._refresh_all()
        self._show_hop_drops(self.selected_hop_index)

    def action_export_csv(self) -> None:
        dest = self.export_dir / "spongebob-twin.csv"
        try:
            out = export_twin_report(
                render_twin_csv(self.twin, self.journey, self.what_if),
                dest,
                force=True,
            )
            self._status_note = f"CSV: {out.name}"
        except (ValueError, OSError) as exc:
            self._status_note = f"ERR: {exc}"
        self.query_one("#twin-msg", Static).update(self._status_note)

    def action_export_html(self) -> None:
        dest = self.export_dir / "spongebob-twin.html"
        try:
            out = export_twin_report(
                render_twin_html(self.twin, self.journey, self.what_if),
                dest,
                force=True,
            )
            self._status_note = f"HTML: {out.name}"
        except (ValueError, OSError) as exc:
            self._status_note = f"ERR: {exc}"
        self.query_one("#twin-msg", Static).update(self._status_note)

    def action_go_back(self) -> None:
        self.app.pop_screen()
