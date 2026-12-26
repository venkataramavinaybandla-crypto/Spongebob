"""Verify Spongebob's delay, jitter and loss against theory.

Runs seeded simulations through the public Spongebob API and compares the
measured numbers with what probability theory predicts. Needs only
`pip install spongebob-cli`.   Run:  python jitter_proof.py
"""
import json
import math
import statistics as st

from spongebob.scenarios.loader import loads_scenario
from spongebob.scenarios.runner import run_scenario


def scenario(hops, packets, interval_ms, seed):
    text = (f'[scenario]\nname = "proof"\ndescription = "proof"\n[flow]\npackets = {packets}\n'
            f'interval_ms = {interval_ms}\nsize_bytes = 64\nseed = {seed}\n')
    for hop in hops:
        hop = {"delay_ms": 0.0, "jitter_ms": 0.0, "loss_pct": 0.0, **hop}
        text += "[[hop]]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in hop.items())
    return loads_scenario(text)


def path(router):
    return [{"name": "client"}, {"name": "router", **router}, {"name": "isp"}, {"name": "server"}]


def latencies(events):
    got = {e.seq: e.total_latency_ms for e in events if e.type == "packet_delivered"}
    return [got[s] for s in sorted(got)]            # in send order


def mean_abs_diff(values):
    return st.mean(abs(b - a) for a, b in zip(values, values[1:]))


def ewma(values):
    """RFC 3550 estimator, re-implemented independently of Spongebob's meter."""
    j, trace = 0.0, []
    for a, b in zip(values, values[1:]):
        j += (abs(b - a) - j) / 16
        trace.append(j)
    return j, st.mean(trace[200:])


def collect():
    out = {}
    out["sweep"] = []
    for jit in (0, 5, 10, 20, 40, 80):
        r = run_scenario(scenario(path({"delay_ms": 100.0, "jitter_ms": float(jit)}), 20000, 250.0, 1))
        m, lat = r.metrics, latencies(r.events)
        out["sweep"].append(dict(J=jit, lo=m.latency_ms.min, hi=m.latency_ms.max, mad=mean_abs_diff(lat),
                                 theory=2 * jit / 3, rfc=m.jitter_ms, reordered=m.reordered))
    out["interval"] = []
    for iv in (5.0, 10.0, 20.0, 40.0, 100.0, 250.0):
        r = run_scenario(scenario(path({"delay_ms": 100.0, "jitter_ms": 20.0}), 20000, iv, 1))
        m = r.metrics
        out["interval"].append(dict(interval=iv, reorder_pct=100 * m.reordered / m.delivered, rfc=m.jitter_ms,
                                    mad=m.jitter_mean_abs_ms, finding="REORDERING" in [f.code for f in r.findings]))
    r = run_scenario(scenario(path({"delay_ms": 100.0, "jitter_ms": 20.0}), 20000, 250.0, 1))
    lat = latencies(r.events)
    fin, avg = ewma(lat)
    out["estimator"] = dict(meter=r.metrics.jitter_ms, independent=fin, time_avg=avg, mad=mean_abs_diff(lat))
    bins = [0] * 20
    for x in lat:
        bins[min(19, int((x - 80) / 2))] += 1
    out["hist"] = bins
    r = run_scenario(scenario(path({"delay_ms": 100.0, "jitter_ms": 10.0, "jitter_model": "normal"}), 20000, 250.0, 1))
    lat = latencies(r.events)
    out["normal"] = dict(sigma=10.0, std=st.pstdev(lat), mad=mean_abs_diff(lat), theory=2 * 10.0 / math.sqrt(math.pi))
    hops = [{"name": n, "delay_ms": 25.0, "jitter_ms": 5.0} for n in ("client", "router", "isp", "server")]
    r = run_scenario(scenario(hops, 20000, 250.0, 2))
    lat = latencies(r.events)
    out["multihop"] = dict(std=st.pstdev(lat), theory=math.sqrt(4 * 25 / 3), lo=min(lat), hi=max(lat))
    hops = [{"name": "client", "delay_ms": 5.0}, {"name": "router", "delay_ms": 60.0, "loss_pct": 5.0},
            {"name": "isp", "delay_ms": 15.0}, {"name": "server", "delay_ms": 20.0}]
    r = run_scenario(scenario(hops, 20000, 10.0, 3))
    m = r.metrics
    out["delay_loss"] = dict(lo=m.latency_ms.min, avg=m.latency_ms.avg, hi=m.latency_ms.max, loss=m.loss_pct,
                             ci=1.96 * math.sqrt(0.05 * 0.95 / m.sent) * 100, lost=m.lost, by_hop=m.loss_by_hop)
    hops = [{"name": "client"}, {"name": "router"},
            {"name": "isp", "loss_model": "gilbert", "p_good_to_bad": 0.05, "p_bad_to_good": 0.25}, {"name": "server"}]
    r = run_scenario(scenario(hops, 40000, 10.0, 5))
    lost = {e.seq for e in r.events if e.type == "packet_dropped"}
    runs, cur = [], 0
    for s in range(40000):
        if s in lost:
            cur += 1
        elif cur:
            runs.append(cur)
            cur = 0
    if cur:
        runs.append(cur)
    out["gilbert"] = dict(loss=r.metrics.loss_pct, theory_loss=100 * 0.05 / 0.30, burst=st.mean(runs),
                          theory_burst=1 / 0.25, bursts=len(runs), longest=max(runs))
    return out


def pct(measured, theory):
    return "n/a" if theory == 0 else f"{100 * (measured - theory) / theory:+.2f}%"


if __name__ == "__main__":
    d = collect()
    print("1. Uniform jitter on one hop (base delay 100 ms, 20,000 packets, one packet every 250 ms)")
    print("| Configured +/- ms | Latency range (ms) | Mean abs delay change | Theory 2J/3 | Error | RFC 3550 estimate |")
    print("|---|---|---|---|---|---|")
    for s in d["sweep"]:
        print(f"| {s['J']} | {s['lo']:.1f} to {s['hi']:.1f} | {s['mad']:.3f} | {s['theory']:.3f} | "
              f"{pct(s['mad'], s['theory'])} | {s['rfc']:.2f} |")
    print("\n2. Send interval vs overtaking (J = 20 ms, so overtaking can start below 2J = 40 ms)")
    print("| Interval (ms) | Out of order | RFC 3550 estimate | Mean abs change (arrival order) | REORDERING finding |")
    print("|---|---|---|---|---|")
    for s in d["interval"]:
        print(f"| {s['interval']:g} | {s['reorder_pct']:.1f}% | {s['rfc']:.2f} | {s['mad']:.2f} | {'yes' if s['finding'] else 'no'} |")
    e = d["estimator"]
    print(f"\n3. RFC 3550 estimator (J = 20): meter {e['meter']:.6f} | independent re-implementation "
          f"{e['independent']:.6f} | run average {e['time_avg']:.3f} | theory 13.333")
    n, mh, dl, g = d["normal"], d["multihop"], d["delay_loss"], d["gilbert"]
    print(f"4. Normal jitter (sigma 10): latency std {n['std']:.3f}; mean abs change {n['mad']:.3f} vs 2*sigma/sqrt(pi) = {n['theory']:.3f} ({pct(n['mad'], n['theory'])})")
    print(f"5. Four hops, each +/-5 ms uniform: latency std {mh['std']:.3f} vs sqrt(4*25/3) = {mh['theory']:.3f} ({pct(mh['std'], mh['theory'])}); range {mh['lo']:.2f} to {mh['hi']:.2f}")
    print(f"6. Delay 100 ms and loss 5%: latency min/avg/max {dl['lo']:.1f}/{dl['avg']:.1f}/{dl['hi']:.1f}; loss {dl['loss']:.2f}% (95% interval 5% +/- {dl['ci']:.2f}); {dl['lost']} lost, by hop {dl['by_hop']}")
    print(f"7. Gilbert-Elliott (p_gb 0.05, p_bg 0.25): loss {g['loss']:.2f}% vs {g['theory_loss']:.2f}%; mean burst {g['burst']:.2f} vs {g['theory_burst']:.2f} over {g['bursts']} bursts; longest {g['longest']}")
