"""Price-path labels for hypothetical demo entries."""


def outcome(*, binary, age, hold, direction, entry, stake, payout, price, bid,
            previous_price, gap, stop, take, fee, slip):
    if gap or (binary and age > hold + 3):
        return "missing_quotes", None
    if binary:
        if age < hold:
            return None
        move = (price - entry) * (-1 if direction == "PUT" else 1)
        return "expiry", stake * (payout / 100 if move > 0 else -1 if move < 0 else 0)
    if price <= entry * (1 - stop):
        reason = "stop_loss"
    elif price >= entry * (1 + take):
        reason = "take_profit"
    elif age >= hold:
        reason = "timeout"
    elif price > previous_price and bid >= entry * (1 + 2 * (fee + slip)):
        reason = "price_rise"
    else:
        return None
    proceeds = stake * bid * (1 - slip) / entry
    return reason, proceeds * (1 - fee) - stake * (1 + fee)
