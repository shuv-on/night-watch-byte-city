"""T14 -- operator unit tests (spec section 14.4)."""

from __future__ import annotations

from app.rules import MISSING, eval_cond, leaf, tag


def test_tag_bool_is_not_num():
    assert tag(True) == "bool"
    assert tag(1) == "num"
    assert tag(1.5) == "num"
    assert tag("x") == "str"
    assert tag(None) == "null"


def test_eq_bool_never_equals_number():
    assert leaf(True, "eq", 1) is False
    assert leaf(1, "eq", True) is False
    assert leaf(True, "eq", True) is True


def test_eq_neq_type_mismatch_is_false():
    assert leaf("7000", "eq", 7000) is False
    assert leaf("7000", "neq", 7000) is False
    assert leaf("7000", "neq", "8000") is True


def test_missing_fact_is_false_for_every_other_op():
    for op in ("eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any"):
        assert leaf(MISSING, op, 1) is False
        assert leaf(None, op, 1) is False


def test_not_over_missing_fact_is_true():
    assert eval_cond({"not": {"fact": "X", "op": "neq", "value": 1}}, {}) is True


def test_not_in_with_missing_is_false():
    assert leaf(MISSING, "not_in", ["a"]) is False


def test_in_and_not_in_empty_list():
    assert leaf("a", "in", []) is False
    assert leaf("a", "not_in", []) is True
    assert leaf(MISSING, "not_in", []) is False


def test_in_type_strict_membership():
    assert leaf("1", "in", [1, "1"]) is True
    assert leaf(True, "in", [1]) is False
    assert leaf(True, "in", [True]) is True
    assert leaf(1, "in", [True]) is False


def test_comparison_ops_reject_non_numbers():
    assert leaf(True, "gt", 1) is False
    assert leaf(True, "lte", 1) is False
    assert leaf("5", "gt", 1) is False
    assert leaf(5, "gt", "1") is False
    assert leaf(5, "gte", 5) is True
    assert leaf(5, "lt", 6) is True
    assert leaf(5, "lte", 5) is True


def test_contains_any():
    assert leaf("CASH out", "contains_any", ["cash"]) is True
    assert leaf(123, "contains_any", ["cash"]) is False
    assert leaf("", "contains_any", [""]) is True
    assert leaf("abc", "contains_any", []) is False
    assert leaf("abc", "contains_any", "cash") is False


def test_contains_any_nfc_normalisation():
    # "e" + combining acute == precomposed "e-acute"
    assert leaf("café", "contains_any", ["café"]) is True
    assert leaf("café", "contains_any", ["CAFÉ"]) is True


def test_is_missing():
    assert leaf(MISSING, "is_missing", None) is True
    assert leaf(None, "is_missing", None) is True
    assert leaf("", "is_missing", None) is False
    assert leaf(0, "is_missing", None) is False


def test_empty_all_is_true_and_empty_any_is_false():
    assert eval_cond({"all": []}, {}) is True
    assert eval_cond({"any": []}, {}) is False


def test_all_any_not_composition():
    cond = {
        "all": [
            {"fact": "a", "op": "eq", "value": 1},
            {"any": [
                {"fact": "b", "op": "eq", "value": 2},
                {"fact": "c", "op": "eq", "value": 3},
            ]},
        ]
    }
    assert eval_cond(cond, {"a": 1, "b": 2}) is True
    assert eval_cond(cond, {"a": 1, "b": 9, "c": 3}) is True
    assert eval_cond(cond, {"a": 1, "b": 9, "c": 9}) is False
    assert eval_cond(cond, {"a": 9}) is False


def test_eq_is_case_sensitive_and_not_trimmed():
    assert leaf("Cash", "eq", "cash") is False
    assert leaf(" Cash ", "eq", "Cash") is False


def test_large_integers_compare_exactly():
    assert leaf(10**20, "gt", 10**19) is True
    assert leaf(10**20, "eq", 10**20) is True


def test_unknown_op_is_false():
    assert leaf(1, "matches", 1) is False
