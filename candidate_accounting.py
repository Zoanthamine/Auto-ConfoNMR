"""Conservation of sampled frames and conditional populations after verification."""
import math


def _sum(values):
    if not all(type(x) in (float, int) and 0 <= x <= 1 for x in values):
        raise ValueError("Expected finite population fractions")
    total = math.fsum(values)
    if abs(total - 1) >= 1e-8:
        raise ValueError("Unnormalized population")
    return total


def trace(*, ensemble, window, selected, optimized, unique, frequency, records, chosen, covered):
    """Use the actual stage memberships. An optimization retry is not a lost frame."""
    stages = {}
    previous = set(ensemble)
    if not previous or len(previous) != len(ensemble):
        raise ValueError("Invalid initial ensemble")
    for name, members in (
            ("energy_window", window), ("selection", selected), ("optimization", optimized),
            ("dft_dedup", unique), ("sp_gate", frequency),
            ("positive_frequency", [r["id"] for r in records]), ("property_selection", chosen)):
        current = set(members)
        if not current or len(current) != len(members) or not current <= previous:
            raise ValueError("Invalid frame set at " + name)
        stages[name] = dict(entering=len(previous), retained=len(current),
                            excluded=sorted(previous - current))
        previous = current

    weight_sum = _sum([r["weight"] for r in records])
    chosen_rows = [r for r in records if r["id"] in previous]
    chosen_sum = _sum([r["nmr_weight"] for r in chosen_rows])
    population = math.fsum(r["weight"] for r in chosen_rows)
    if (not population or type(covered) not in (float, int) or not math.isfinite(covered)
            or abs(covered - population) >= 1e-8
            or any(abs(r["nmr_weight"] - r["weight"] / population) >= 1e-8 for r in chosen_rows)):
        raise ValueError("Wrong property coverage or normalized weight")
    return dict(stages=stages, weight_sum=weight_sum, selected_weight_sum=chosen_sum,
                selected_population=population)
