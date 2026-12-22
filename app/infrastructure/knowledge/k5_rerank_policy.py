"""Separate completed-response quality from an online latency counterfactual.

This pure projection performs no I/O. The online result is a simulation of the
single-request budget, not an implemented online application or measured SLA.
"""
from __future__ import annotations

import math

from app.infrastructure.knowledge.k5_retrieval import rerank_or_fallback

POLICY_VERSION = "k5-rerank-dual-budget-v1"


def project_rerank_budgets(candidates, results=None, *, error=None,
                           original_request_seconds=None, online_budget_seconds=3):
    if (isinstance(online_budget_seconds, bool)
            or not isinstance(online_budget_seconds, (int, float))
            or not math.isfinite(online_budget_seconds) or online_budget_seconds <= 0):
        raise ValueError("online budget must be positive and finite")
    # A completed response is judged on its ID/score contract, not discarded
    # because its original latency exceeded the online fallback budget.
    offline = rerank_or_fallback(candidates, results, error=error,
                                 elapsed_ms=0, timeout_ms=float("inf"))
    online = dict(offline)
    known = (not isinstance(original_request_seconds, bool)
             and isinstance(original_request_seconds, (int, float))
             and math.isfinite(original_request_seconds) and original_request_seconds >= 0)
    if not offline["degraded"]:
        if not known or original_request_seconds > online_budget_seconds:
            online = dict(ranking=list(candidates), degraded=True,
                          reason="online_budget_exceeded" if known else "unknown_original_request_latency")
    online.update(simulation=True, budget_seconds=online_budget_seconds,
                  latency_scope="original_single_HTTP_request_not_batch_queue",
                  online_application_connected=False)
    return dict(policy_version=POLICY_VERSION, offline=offline,
                online_counterfactual=online,
                original_request_seconds=original_request_seconds if known else None)
