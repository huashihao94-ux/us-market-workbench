"""Research helper for the author's >200% stock-month return rule.

The source does not define a numerical mismatch tolerance. A caller must
independently establish corroboration or contradiction for the same stock
and period before promoting an extreme return. A missing price is never
repaired by market capitalization alone.
"""
import math


def reconcile_stock_month_return(stock_return, *, evidence="unverified",
                                 start_cap=None, end_cap=None):
    """Return (value, status); caps must match the security and both boundaries.

    Allowed evidence: unverified, agrees, contradicted_same_security.
    Evidence is not inferred from the magnitudes passed to this function.
    """
    if evidence not in {"unverified", "agrees", "contradicted_same_security"}:
        raise ValueError("unknown market-cap evidence")
    if stock_return is None or not math.isfinite(stock_return) or stock_return < -1:
        return None, "invalid_or_missing_price_return"
    if stock_return <= 2:
        return stock_return, "original"
    if any(v is None or not math.isfinite(v) or v <= 0 for v in (start_cap, end_cap)):
        return None, "review_missing_valid_cap_pair"
    cap_return = end_cap / start_cap - 1
    if not math.isfinite(cap_return):
        return None, "review_invalid_cap_return"
    if evidence == "agrees":
        return stock_return, "original_corroborated"
    if evidence == "contradicted_same_security":
        return cap_return, "substituted_verified_cap_return"
    return None, "review_mismatch_not_established"
