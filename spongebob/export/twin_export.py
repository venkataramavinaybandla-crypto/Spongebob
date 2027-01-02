# Role: Export Network Twin models, packet journeys, and what-if runs to CSV and offline HTML.
# Inputs: TwinModel, JourneyResult, optional WhatIfResult, and user-specified output path.
# Output: Formula-safe CSV and self-contained escaped offline HTML written atomically.
# Threats: CSV formula injection, XSS from hostile PTR/target names, accidental overwrite.
# Stack: Python 3 stdlib (csv, html, io, os, pathlib, tempfile), spongebob.export.exporter.

from __future__ import annotations

import csv
import html
import io
import os
import tempfile
from pathlib import Path

from spongebob.engine.journey import JourneyResult
from spongebob.twin.model import TwinModel, WhatIfResult

from .exporter import _escape_csv_cell


def _fmt_opt_ms(value: float | None) -> str:
    return "unavailable" if value is None else f"{value:.2f}"


def _fmt_opt_pct(value: float | None) -> str:
    return "unavailable" if value is None else f"{value:.2f}%"


def _esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def render_twin_csv(
    twin: TwinModel,
    journey: JourneyResult,
    what_if: WhatIfResult | None = None,
) -> str:
    """Render Network Twin summary, hop stats, and packet journeys as formula-safe CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "variant",
            "seq",
            "attempt",
            "original_seq",
            "payload",
            "size_bytes",
            "send_time_ms",
            "outcome",
            "drop_hop",
            "drop_direction",
            "drop_reason",
            "total_time_ms",
            "label",
            "hop_timeline",
        ]
    )

    runs: list[tuple[str, JourneyResult]] = [("baseline", journey)]
    if what_if is not None:
        runs.append((f"what_if({what_if.change_desc})", what_if.after))

    for variant, run in runs:
        for j in run.journeys:
            timeline = "; ".join(
                f"{h.direction}:{h.hop_name}"
                f"(arr={h.arrival_ms:.2f},qw={h.queue_wait_ms:.2f},"
                f"ld={h.link_delay_ms:.2f},dep={h.departure_ms:.2f},{h.outcome})"
                for h in j.hops
            )
            writer.writerow(
                [
                    _escape_csv_cell(variant),
                    j.seq,
                    j.attempt,
                    j.original_seq,
                    _escape_csv_cell(j.payload),
                    j.size_bytes,
                    f"{j.send_time_ms:.2f}",
                    _escape_csv_cell(j.outcome),
                    _escape_csv_cell(j.drop_hop or ""),
                    _escape_csv_cell(j.drop_direction or ""),
                    _escape_csv_cell(j.drop_reason or ""),
                    f"{j.total_time_ms:.2f}",
                    _escape_csv_cell(j.label),
                    _escape_csv_cell(timeline),
                ]
            )

    # Append labeled hop-level section
    writer.writerow([])
    writer.writerow(
        [
            "section",
            "target",
            "predicted_rtt_ms",
            "predicted_label",
            "measured_rtt_ms",
            "measured_label",
            "error_pct",
            "estimate_incomplete",
        ]
    )
    cmp = twin.comparison
    err_cell = (
        "not comparable"
        if cmp.error_label == "not comparable"
        else _fmt_opt_pct(cmp.error_pct)
    )
    writer.writerow(
        [
            "summary",
            _escape_csv_cell(twin.target),
            f"{cmp.predicted_rtt_ms:.2f}",
            _escape_csv_cell(cmp.predicted_label),
            _escape_csv_cell(_fmt_opt_ms(cmp.measured_rtt_ms)),
            _escape_csv_cell(cmp.measured_label),
            _escape_csv_cell(err_cell),
            str(twin.estimate_incomplete),
        ]
    )
    writer.writerow([])
    writer.writerow(
        [
            "section",
            "hop_number",
            "hop_name",
            "ip",
            "hostname",
            "trace_status",
            "measured_median_rtt_ms",
            "measured_label",
            "estimated_delay_ms",
            "delay_label",
            "gap_before",
            "negative_delta",
            "location",
        ]
    )
    for h in twin.hops:
        writer.writerow(
            [
                "hop",
                h.hop_number,
                _escape_csv_cell(h.name),
                _escape_csv_cell(h.ip or "unavailable"),
                _escape_csv_cell(h.hostname or "unavailable"),
                _escape_csv_cell(h.status),
                _escape_csv_cell(_fmt_opt_ms(h.measured_median_rtt_ms)),
                _escape_csv_cell(h.measured_label),
                _escape_csv_cell(_fmt_opt_ms(h.estimated_delay_ms)),
                _escape_csv_cell(h.delay_label),
                str(h.gap_before),
                str(h.negative_delta),
                _escape_csv_cell(h.location),
            ]
        )

    return buf.getvalue()


def render_twin_html(
    twin: TwinModel,
    journey: JourneyResult,
    what_if: WhatIfResult | None = None,
) -> str:
    """Render a self-contained offline HTML report with all text HTML-escaped."""
    s = journey.summary
    cmp = twin.comparison

    stats_by_idx_dir = {
        (st.hop_index, st.direction): st for st in s.per_hop_stats
    }

    hop_rows: list[str] = []
    for idx, th in enumerate(twin.hops):
        flags: list[str] = []
        if th.status == "no reply":
            flags.append('<span class="badge warn">no reply</span>')
        if th.gap_before:
            flags.append('<span class="badge warn">gap before</span>')
        if th.negative_delta:
            flags.append('<span class="badge crit">negative clamped</span>')
        out_st = stats_by_idx_dir.get((idx, "outbound"))
        in_st = stats_by_idx_dir.get((idx, "inbound"))
        out_txt = (
            f"{out_st.entered}/{out_st.dropped}/{out_st.forwarded}"
            if out_st is not None
            else "unavailable"
        )
        in_txt = (
            f"{in_st.entered}/{in_st.dropped}/{in_st.forwarded}"
            if in_st is not None
            else "unavailable"
        )
        hop_rows.append(
            "<tr>"
            f"<td>{th.hop_number}</td>"
            f"<td>{_esc(th.ip or 'unavailable')}</td>"
            f"<td>{_esc(th.hostname or 'unavailable')}</td>"
            f"<td>{_esc(th.status)}</td>"
            f"<td>{_esc(_fmt_opt_ms(th.measured_median_rtt_ms))} <span class=\"tag\">{_esc(th.measured_label)}</span></td>"
            f"<td>{_esc(_fmt_opt_ms(th.estimated_delay_ms))} <span class=\"tag\">{_esc(th.delay_label)}</span></td>"
            f"<td>{_esc(th.location)}</td>"
            f"<td>{_esc(out_txt)}</td>"
            f"<td>{_esc(in_txt)}</td>"
            f"<td>{' '.join(flags) or 'ok'}</td>"
            "</tr>"
        )

    packet_blocks: list[str] = []
    for j in journey.journeys:
        hop_items = "".join(
            "<tr>"
            f"<td>{h.hop_index + 1}</td>"
            f"<td>{_esc(h.hop_name)}</td>"
            f"<td>{_esc(h.direction)}</td>"
            f"<td>{h.arrival_ms:.2f}</td>"
            f"<td>{h.queue_wait_ms:.2f}</td>"
            f"<td>{h.link_delay_ms:.2f}</td>"
            f"<td>{h.departure_ms:.2f}</td>"
            f"<td>{_esc(h.outcome)}{(' (' + _esc(h.drop_reason) + ')') if h.drop_reason else ''}</td>"
            "</tr>"
            for h in j.hops
        )
        retry_note = f" (retry of seq {j.original_seq})" if j.attempt > 1 else ""
        drop_note = (
            f" | drop={_esc(j.drop_hop)} [{_esc(j.drop_direction)}, {_esc(j.drop_reason)}]"
            if j.drop_hop
            else ""
        )
        packet_blocks.append(
            "<details>"
            f"<summary>seq={j.seq} att={j.attempt}{_esc(retry_note)} "
            f"payload={_esc(j.payload)} size={j.size_bytes}B "
            f"send={j.send_time_ms:.2f}ms total={j.total_time_ms:.2f}ms "
            f"outcome={_esc(j.outcome)}{drop_note} "
            f'<span class="tag">{_esc(j.label)}</span></summary>'
            "<table><thead><tr><th>Hop</th><th>Name</th><th>Dir</th>"
            "<th>Arrival (ms)</th><th>Queue Wait (ms)</th><th>Link Delay (ms)</th>"
            "<th>Departure (ms)</th><th>Outcome</th></tr></thead>"
            f"<tbody>{hop_items}</tbody></table>"
            "</details>"
        )

    what_if_html = ""
    if what_if is not None:
        wi = what_if
        what_if_html = (
            "<section><h2>What-If Comparison <span class=\"tag\">SIMULATED</span></h2>"
            f"<p>Hop: <strong>{_esc(wi.hop_name)}</strong> | Change: <code>{_esc(wi.change_desc)}</code> "
            f"| Seed: {_esc(wi.seed)}</p>"
            "<table><thead><tr><th>Metric</th><th>Before</th><th>After</th><th>Delta</th></tr></thead><tbody>"
            f"<tr><td>Avg RTT (ms)</td><td>{_esc(_fmt_opt_ms(wi.before.summary.avg_rtt_ms))}</td>"
            f"<td>{_esc(_fmt_opt_ms(wi.after.summary.avg_rtt_ms))}</td>"
            f"<td>{_esc(_fmt_opt_ms(wi.delta_avg_rtt_ms))}</td></tr>"
            f"<tr><td>Delivered</td><td>{wi.before.summary.delivered}</td>"
            f"<td>{wi.after.summary.delivered}</td><td>{wi.delta_delivered:+d}</td></tr>"
            f"<tr><td>Permanently Lost</td><td>{wi.before.summary.permanently_lost}</td>"
            f"<td>{wi.after.summary.permanently_lost}</td><td>{wi.delta_permanently_lost:+d}</td></tr>"
            f"<tr><td>Retries</td><td>{wi.before.summary.retries}</td>"
            f"<td>{wi.after.summary.retries}</td><td>{wi.delta_retries:+d}</td></tr>"
            "</tbody></table></section>"
        )

    incomplete_banner = (
        '<div class="warn-box">Estimate incomplete: destination not reached.</div>'
        if twin.estimate_incomplete
        else ""
    )

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        f"<title>Spongebob Network Twin — {_esc(twin.target)}</title>"
        "<style>"
        "body{font-family:monospace;background:#0a0f0c;color:#d6f5d6;margin:16px;line-height:1.4}"
        "h1,h2{color:#34d399;border-bottom:1px solid #1f4d3a;padding-bottom:4px}"
        ".cards{display:flex;flex-wrap:wrap;gap:10px;margin:12px 0}"
        ".card{border:1px solid #1f4d3a;padding:8px 12px;background:#0e1712;min-width:140px}"
        ".tag{font-size:11px;border:1px solid #34d399;padding:0 4px;margin-left:4px;color:#34d399}"
        ".badge{font-size:11px;padding:1px 5px;border-radius:3px}"
        ".warn{background:#523c00;color:#fde68a}"
        ".crit{background:#5c1919;color:#fca5a5}"
        ".warn-box{border:1px solid #fde68a;background:#3a2b00;color:#fde68a;padding:8px;margin:10px 0}"
        "table{border-collapse:collapse;width:100%;margin:8px 0;font-size:13px}"
        "th,td{border:1px solid #1f4d3a;padding:4px 6px;text-align:left}"
        "th{background:#12241b;color:#a7f3d0}"
        "details{border:1px solid #1f4d3a;padding:4px 8px;margin:4px 0;background:#0e1712}"
        "summary{cursor:pointer}"
        "</style></head><body>"
        f"<h1>Spongebob Network Twin — {_esc(twin.target)}</h1>"
        f"<p>Trace status: <strong>{_esc(twin.trace_status)}</strong> — {_esc(twin.trace_message)} "
        "| Location: <code>unavailable</code> (disabled; no external lookups)</p>"
        f"{incomplete_banner}"
        '<div class="cards">'
        f'<div class="card">Hops<br><strong>{s.hop_count}</strong></div>'
        f'<div class="card">Originals <span class="tag">SIMULATED</span><br><strong>{s.original_packets}</strong></div>'
        f'<div class="card">Retries <span class="tag">SIMULATED</span><br><strong>{s.retries}</strong></div>'
        f'<div class="card">Delivered <span class="tag">SIMULATED</span><br><strong>{s.delivered}</strong></div>'
        f'<div class="card">Perm Lost <span class="tag">SIMULATED</span><br><strong>{s.permanently_lost}</strong></div>'
        f'<div class="card">Predicted RTT <span class="tag">{_esc(cmp.predicted_label)}</span><br><strong>{_esc(_fmt_opt_ms(cmp.predicted_rtt_ms))} ms</strong></div>'
        f'<div class="card">Measured RTT <span class="tag">{_esc(cmp.measured_label)}</span><br><strong>{_esc(_fmt_opt_ms(cmp.measured_rtt_ms))} ms</strong></div>'
        f'<div class="card">Error (%)<br><strong>{_esc("not comparable" if cmp.error_label == "not comparable" else _fmt_opt_pct(cmp.error_pct))}</strong></div>'
        "</div>"
        "<section><h2>Hop Funnel &amp; Link Delays</h2>"
        "<table><thead><tr><th>#</th><th>IP</th><th>PTR</th><th>Status</th>"
        "<th>Median RTT</th><th>Est Link Delay</th><th>Location</th>"
        "<th>Out (E/D/F)</th><th>In (E/D/F)</th><th>Flags</th></tr></thead>"
        f"<tbody>{''.join(hop_rows)}</tbody></table></section>"
        f"{what_if_html}"
        '<section><h2>Packet Journeys <span class="tag">SIMULATED</span></h2>'
        f"{''.join(packet_blocks)}</section>"
        "</body></html>\n"
    )


def export_twin_report(
    content: str,
    path: str | Path,
    *,
    allowed_exts: tuple[str, ...] = (".csv", ".html"),
    force: bool = False,
) -> Path:
    """Atomically write rendered Network Twin CSV or HTML report."""
    out_path = Path(path)
    ext = out_path.suffix.lower()
    if ext not in allowed_exts:
        raise ValueError(f"Unsupported export format {out_path.suffix!r}. Supported: {', '.join(allowed_exts)}")
    if not out_path.parent.is_dir():
        raise FileNotFoundError(f"Parent directory does not exist: {out_path.parent}")
    if out_path.exists() and not force:
        raise FileExistsError(f"File already exists (use --force to overwrite): {out_path}")

    tmp_fd, tmp_name = tempfile.mkstemp(dir=out_path.parent, prefix=".spongebob_twin_", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, out_path)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink()
        raise
    return out_path
