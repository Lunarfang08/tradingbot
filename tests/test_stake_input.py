from quotex.executor import QuotexExecutor


class FakeLoc:
    def __init__(self, val, cls="input-control__input", ph=""):
        self.val, self.cls, self.ph = val, cls, ph

    def input_value(self, timeout=0):
        return self.val

    def get_attribute(self, n):
        return {"placeholder": self.ph, "class": self.cls}.get(n, "")


def _ex():
    return QuotexExecutor.__new__(QuotexExecutor)


def test_stake_field_with_dollar_value_is_accepted_and_timer_rejected():
    ex = _ex()
    assert ex._looks_like_stake_input(FakeLoc("300 $"))
    assert not ex._looks_like_stake_input(FakeLoc("00:01:00", ph="00:00:30"))
    assert ex._read_stake_value(FakeLoc("2 $")) == 2.0
