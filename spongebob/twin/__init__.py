# Role: Package exports for Network Twin tracing, modeling, and what-if analysis.
# Inputs: Re-exports from trace.py and model.py.
# Output: Public API for spongebob.twin.
# Threats: Circular imports; keep exports minimal and acyclic.
# Stack: Python 3 package initializer.

from .model import (
    RttComparison,
    TwinHop,
    TwinModel,
    WhatIfResult,
    build_twin_from_trace,
    compare_predicted_vs_measured,
    run_what_if,
)
from .trace import (
    MAX_TRACE_HOPS,
    TraceHop,
    TraceResult,
    attach_reverse_dns,
    build_trace_command,
    parse_traceroute_output,
    parse_tracert_output,
    trace_path,
    validate_trace_host,
)

__all__ = [
    "MAX_TRACE_HOPS",
    "RttComparison",
    "TraceHop",
    "TraceResult",
    "TwinHop",
    "TwinModel",
    "WhatIfResult",
    "attach_reverse_dns",
    "build_trace_command",
    "build_twin_from_trace",
    "compare_predicted_vs_measured",
    "parse_traceroute_output",
    "parse_tracert_output",
    "run_what_if",
    "trace_path",
    "validate_trace_host",
]
