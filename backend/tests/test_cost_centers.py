import pytest

from backend.app.cost_centers import COST_CENTERS, business_unit_for_applicant, effective_request_applicant


def test_roster_covers_21_distinct_people_in_source_order():
    assert [entry["number"] for entry in COST_CENTERS] == list(range(1, 22))
    assert len({entry["name"] for entry in COST_CENTERS}) == 21
    for entry in COST_CENTERS:
        assert business_unit_for_applicant(entry["name"]) == entry["business_unit"]
        assert business_unit_for_applicant(entry["foreign_name"]) == entry["business_unit"]
        assert business_unit_for_applicant(entry["name"] + entry["foreign_name"]) == entry["business_unit"]


@pytest.mark.parametrize("name", ["曹舒婷", "周文杰", "彭坤", "施鸣坤"])
def test_workbench_examples_map_by_applicant(name):
    assert business_unit_for_applicant(name) == "施鸣坤"


@pytest.mark.parametrize(("name", "unit"), [
    ("  Wendy ", "FC中心"),
    ("邹琼 June Zou", "FC中心"),
    ("陈傲翔（Austin）", "翟泽洋"),
    ("ｅｌｌａ", "HR中心"),
    ("周汉军Tony", "YW MOLDES/UV"),
    ("彭", None),
    ("张三 Wendy", None),
    ("周文杰、彭坤", None),
    ("", None),
    (None, None),
])
def test_matches_only_complete_roster_aliases(name, unit):
    assert business_unit_for_applicant(name) == unit


def test_request_applicant_preserves_explicit_override_and_only_falls_back_on_null():
    record = {"raw_extra": {"external_source": {"applicant": "曹舒婷"}}}
    assert effective_request_applicant(record) == "曹舒婷"
    assert effective_request_applicant({**record, "applicant": None}) == "曹舒婷"
    assert effective_request_applicant({**record, "applicant": "尹桂仪"}) == "尹桂仪"
    assert effective_request_applicant({**record, "applicant": ""}) == ""


@pytest.mark.parametrize("raw_extra", [None, [], {"external_source": []}, {"external_source": {}}])
def test_missing_or_malformed_external_applicant(raw_extra):
    assert effective_request_applicant({"raw_extra": raw_extra}) is None
