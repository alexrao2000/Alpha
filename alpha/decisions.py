"""Provider-neutral decision telemetry: choose first, diagnose uncertainty separately."""
from __future__ import annotations

import math


def probability(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Probabilities must be numeric.")
    if not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError("Probabilities must be finite and in [0, 1].")
    return float(value)


def analyze_decision(row, *, min_probability=0.6, min_margin=0.15):
    """Analyze equal-utility alternatives; never change the maximum-probability choice.

    Categorical probabilities describe mutually exclusive outcomes; independent
    success estimates need not sum to one. Neither is necessarily calibrated.
    """
    if not isinstance(row, dict):
        raise ValueError("Decision must be an object.")
    threshold, margin_threshold = probability(min_probability), probability(min_margin)
    raw = row.get("probabilities")
    if not isinstance(raw, dict) or not raw or any(not isinstance(k, str) or not k for k in raw):
        raise ValueError("Supply a nonempty mapping of option names to probabilities.")
    probs = {k: probability(v) for k, v in raw.items()}
    mode = row.get("mode", "categorical")
    if mode not in ("categorical", "independent"):
        raise ValueError("Unknown probability mode.")
    if mode == "categorical" and not math.isclose(sum(probs.values()), 1.0, abs_tol=1e-6):
        raise ValueError("Categorical probabilities must sum to one.")
    ranked = sorted(probs, key=lambda k: (-probs[k], k))
    choice = ranked[0]
    top = probs[choice]
    margin = top - probs[ranked[1]] if len(ranked) > 1 else None
    ties = [k for k in ranked if probs[k] == top]
    entropy = None
    if mode == "categorical":
        entropy = (-sum(p * math.log(p) for p in probs.values() if p > 0) /
                   math.log(len(probs))) if len(probs) > 1 else 0.0
    flags = []
    if top < threshold:
        flags.append("low_top_probability")
    if margin is not None and margin < margin_threshold:
        flags.append("small_margin")
    if len(ties) > 1:
        flags.append("tie")
    observed = row.get("chosen")
    if observed is not None and observed not in probs:
        raise ValueError("Recorded choice is not a supplied option.")
    actual = row.get("correct_option")
    if actual is not None and (mode != "categorical" or actual not in probs):
        raise ValueError("correct_option requires a categorical option.")
    success = row.get("observed_success")
    if success is not None and type(success) is not bool:
        raise ValueError("observed_success must be boolean.")
    if success is not None and observed is None:
        raise ValueError("observed_success requires the actual recorded choice.")
    if actual is not None and success is not None and success != (observed == actual):
        raise ValueError("Recorded success conflicts with the correct option.")
    return {
        "id": row.get("id"), "mode": mode, "source": row.get("source"),
        "probabilities": probs, "recommended_choice": choice, "tied_options": ties,
        "top_probability": top, "margin": margin, "normalized_entropy": entropy,
        "uncertain": bool(flags), "uncertainty_flags": flags,
        "recorded_choice": observed,
        "recorded_choice_probability": probs[observed] if observed is not None else None,
        "recorded_choice_is_maximum": observed in ties if observed is not None else None,
        "correct_option": actual,
        "recommended_correct": choice == actual if actual is not None else None,
        "observed_success": (observed == actual if observed is not None and actual is not None else success),
        "categorical_brier": (sum((p - (k == actual)) ** 2 for k, p in probs.items())
                              if actual is not None else None),
        "categorical_log_loss": (-math.log(probs[actual]) if actual is not None and probs[actual] > 0 else None),
        "zero_probability_outcome": actual is not None and probs[actual] == 0,
    }


def analyze_decisions(rows, *, min_probability=0.6, min_margin=0.15):
    if not isinstance(rows, list):
        raise ValueError("Expected a list of decision records.")
    probability(min_probability)
    probability(min_margin)
    results = [analyze_decision(r, min_probability=min_probability, min_margin=min_margin) for r in rows]
    labeled = [(r["top_probability"], r["recommended_correct"]) for r in results
               if r["recommended_correct"] is not None]
    # For independent estimates, only evaluate the actually executed option.
    executed = [(r["recorded_choice_probability"], r["observed_success"]) for r in results
                if r["recorded_choice_probability"] is not None and r["observed_success"] is not None]
    def calibration(pairs):
        bins = []
        for i in range(10):
            values = [(p, y) for p, y in pairs if min(int(p * 10), 9) == i]
            if values:
                bins.append({"lower": i / 10, "upper": (i + 1) / 10, "count": len(values),
                             "mean_probability": sum(p for p, _ in values) / len(values),
                             "observed_success_rate": sum(y for _, y in values) / len(values)})
        return {"count": len(pairs), "accuracy": sum(y for _, y in pairs) / len(pairs) if pairs else None,
                "brier": sum((p - y) ** 2 for p, y in pairs) / len(pairs) if pairs else None,
                "bins": bins}
    full = [r for r in results if r["correct_option"] is not None]
    zero = sum(r["zero_probability_outcome"] for r in full)
    return {"version": 1, "count": len(results), "uncertain_count": sum(r["uncertain"] for r in results),
            "policy": {"choice": "argmax", "tie_break": "lexicographic",
                       "min_probability": min_probability, "min_margin": min_margin,
                       "uncertainty_changes_choice": False},
            "recommended_calibration": calibration(labeled), "executed_calibration": calibration(executed),
            "categorical_scores": {"count": len(full), "zero_probability_outcomes": zero,
                "mean_brier": sum(r["categorical_brier"] for r in full) / len(full) if full else None,
                "mean_log_loss": sum(r["categorical_log_loss"] for r in full) / len(full) if full and not zero else None},
            "decisions": results}


def routing_policy(row, *, policy="argmax", tiers=None, inference_cost=None,
                   error_loss=None, min_probability=0.6, min_margin=0.15):
    """Explicit alternatives for benchmarking, not implicit argmax overrides."""
    result = analyze_decision(row, min_probability=min_probability, min_margin=min_margin)
    winner = result["recommended_choice"]
    selected, estimates = winner, None
    if policy == "escalate":
        if result["mode"] != "categorical" or not isinstance(tiers, list) or len(tiers) != len(set(tiers)) or set(tiers) != set(result["probabilities"]):
            raise ValueError("Escalation requires ordered tiers matching categorical labels.")
        if result["uncertain"]:
            selected = tiers[min(tiers.index(winner) + 1, len(tiers) - 1)]
    elif policy == "expected-loss":
        if result["mode"] != "categorical" or not isinstance(inference_cost, dict) or not inference_cost:
            raise ValueError("Expected loss requires a categorical distribution and action costs.")
        if not isinstance(error_loss, dict) or set(error_loss) != set(inference_cost):
            raise ValueError("Supply a loss row for every action.")
        def nonnegative(value):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError("Costs must be finite nonnegative numbers.")
            return value
        estimates = {}
        for action, cost in inference_cost.items():
            losses = error_loss[action]
            if not isinstance(losses, dict) or set(losses) != set(result["probabilities"]):
                raise ValueError("Each loss row must cover every difficulty.")
            estimates[action] = nonnegative(cost) + sum(p * nonnegative(losses[d])
                                                       for d, p in result["probabilities"].items())
        selected = min(estimates, key=lambda a: (estimates[a], a))
    elif policy != "argmax":
        raise ValueError("Unknown routing policy.")
    return {**result, "policy": policy, "selected_action": selected,
            "expected_losses": estimates, "changed_from_argmax": selected != winner}
