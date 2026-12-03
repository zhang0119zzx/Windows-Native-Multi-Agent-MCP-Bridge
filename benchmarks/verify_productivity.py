"""Trusted external acceptance cases. Invoked in isolated Python mode, not an OS sandbox."""
import sys
from pathlib import Path


def expect_value_error(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def verify(case, repo):
    sys.path.insert(0, str(Path(repo).resolve()))
    if case == "small-bug":
        from limits import clamp
        for value, lo, hi, expected in [(-2, 0, 5, 0), (3, 0, 5, 3), (7, 0, 5, 5), (2, 2, 2, 2), (-3, -5, -1, -3)]:
            assert clamp(value, lo, hi) == expected
        expect_value_error(clamp, 0, 2, 1)
    elif case == "independent":
        from stats import count_open
        from formatters import format_item
        items = [{"title": "a", "done": False}, {"title": "b", "done": True}, {"title": "c", "done": 0}]
        before = [dict(x) for x in items]
        assert count_open(items) == 1 and count_open([]) == 0 and items == before
        assert format_item(items[0]) == "[ ] a"
        assert format_item(items[1]) == "[x] b"
        assert items == before
    elif case == "coupled":
        from stock import reserve
        from orders import place_order
        stock = {"a": 5, "b": 2}
        assert reserve(stock, "a", 2) == {"a": 3, "b": 2} and stock == {"a": 5, "b": 2}
        assert place_order(stock, [("a", 2), ("a", 3), ("b", 1)]) == {"a": 0, "b": 1}
        assert stock == {"a": 5, "b": 2}
        empty = place_order(stock, [])
        assert empty == stock and empty is not stock
        for sku, amount in [("a", 0), ("a", -1), ("missing", 1), ("b", 3)]:
            expect_value_error(reserve, stock, sku, amount)
        expect_value_error(place_order, stock, [("a", 1), ("b", 3)])
        assert stock == {"a": 5, "b": 2}
    else:
        raise ValueError("unknown case")


if __name__ == "__main__":
    verify(sys.argv[1], sys.argv[2])
