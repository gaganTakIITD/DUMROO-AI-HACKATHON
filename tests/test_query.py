"""Counts, disclosure control and the HTTP API."""

import pytest
from conftest import HBA1C, QUESTION, standard
from fastapi.testclient import TestClient

from minicdp.api import create_app
from minicdp.pipeline import DATABASE
from minicdp.query import REFUSAL, CohortQuery, count_patients, counts_by

HIGH = {"code": "4548-4", "op": ">", "value": 5.7}
ALL_TESTED = {"code": "4548-4", "op": ">", "value": 1}
DIABETES = {"diagnoses": ["44054006"]}


def ask(built, con, **query):
    return count_patients(con, CohortQuery.model_validate(query), built.ledger(con))


@pytest.fixture
def built(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    rows = folder.rows["patients"]
    folder.diagnosis(rows[0]["Id"], code="999999")  # a diagnosis one person has
    for row in rows[:30]:  # 30 patients: 25 with high HbA1c plus 5 more
        folder.diagnosis(row["Id"], code="777777")
    return make_build(folder)


@pytest.fixture
def client(built):
    return TestClient(create_app(built.out / DATABASE))


def test_small_and_empty_groups_are_refused(built):
    with built.connect() as con:
        assert ask(built, con, diagnoses=["999999"]) is None
        assert ask(built, con, diagnoses=["000000"]) is None


@pytest.mark.parametrize("broad_first", [True, False])
def test_two_answers_that_differ_by_a_handful_are_never_both_released(built, broad_first):
    broad = {"diagnoses": ["777777"]}  # 30 patients
    narrow = {"diagnoses": ["777777"], "labs": [HIGH]}  # 25 of them
    first, second = (broad, narrow) if broad_first else (narrow, broad)
    with built.connect() as con:
        assert ask(built, con, **first) is not None
        assert ask(built, con, **second) is None
        assert ask(built, con, **first) is not None  # repeating an answer is fine


def test_four_queries_cannot_be_combined_to_isolate_three_people(make_build, tmp_path):
    """A - A&X - A&Y + A&X&Y = 3, although every pair differs by 10 or more."""
    folder = standard(tmp_path / "data")
    ids = [row["Id"] for row in folder.rows["patients"]]
    for index, patient in enumerate(ids[:43]):
        folder.diagnosis(patient, code="100")
        if index < 25:  # X: 0-24
            folder.diagnosis(patient, code="200")
        if index < 10 or 25 <= index < 40:  # Y: 0-9 and 25-39; 40-42 have neither
            folder.diagnosis(patient, code="300")
    built = make_build(folder)

    with built.connect() as con:
        ledger = built.ledger(con)
        results = [
            count_patients(con, CohortQuery(diagnoses=codes), ledger)
            for codes in (["100"], ["100", "200"], ["100", "300"], ["100", "200", "300"])
        ]

    assert results[:2] == [43, 25]
    assert None in results[2:]


def test_nearly_everyone_is_refused(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    for row in folder.rows["patients"][:50]:  # all but 5 of the 55
        folder.diagnosis(row["Id"], code="888888")
    built = make_build(folder)
    with built.connect() as con:
        assert ask(built, con, diagnoses=["888888"]) is None


def test_catalogue_is_rounded_and_hides_small_groups(built):
    with built.connect() as con:
        rows = counts_by(con, "diagnoses")
    assert {r["code"]: r["patients_at_least"] for r in rows} == {"44054006": 40, "777777": 30}


def test_only_tests_that_can_be_compared_are_offered(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    for row in folder.rows["patients"][:12]:
        folder.lab(row["Id"], "Never smoker", code="72166-2", kind="text", unit="")
    built = make_build(folder)
    with built.connect() as con:
        assert [r["code"] for r in counts_by(con, "labs")] == ["4548-4"]


def test_same_day_test_does_not_count_as_after(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    for row in folder.rows["patients"][25:40]:  # diabetic, on metformin, HbA1c 5.5 later
        folder.lab(row["Id"], "9.0", code=HBA1C, when="2010-01-01T23:59:59Z")
    built = make_build(folder)
    with built.connect() as con:
        assert count_patients(con, QUESTION, built.ledger(con)) == 25


def test_api_counts_and_refuses_without_detail(client):
    assert client.post("/count", json=DIABETES).json() == {"patients": 40}
    for query in ({"diagnoses": ["999999"]}, {"diagnoses": ["nothing"]}):
        response = client.post("/count", json=query)
        assert (response.status_code, response.json()) == (403, {"detail": REFUSAL})


@pytest.mark.parametrize(
    "query",
    [
        {"sql": "SELECT * FROM patient"},
        {"patient_key": "P00000000000000000000"},
        {"drugs": [{"name": "metformin", "min_age_at_first": 19}]},  # not an age band
        {"labs": [{**HIGH, "value": 5.7001}]},  # too fine a threshold
        {"labs": [{**HIGH, "op": "> 0 OR 1=1 --"}]},
        {"labs": [{**HIGH, "code": "x' OR '1'='1"}]},
    ],
)
def test_api_rejects_anything_outside_the_query_shape(client, query):
    assert client.post("/count", json=query).status_code == 422


def test_api_treats_injection_as_a_plain_string(client):
    response = client.post("/count", json={"diagnoses": ["' OR '1'='1"]})
    assert response.status_code == 403


def test_api_has_no_route_that_returns_records(client):
    paths = set(client.get("/openapi.json").json()["paths"])
    assert paths == {"/ask", "/count", "/counts/{grouping}"}
    assert client.get("/counts/patients").status_code == 422


@pytest.mark.parametrize(
    "body",
    [
        '{"labs":[{"code":"4548-4","op":">","value":NaN}]}',
        '{"labs":[{"code":"4548-4","op":">","value":1e999}]}',
        '{"diagnoses":["\\ud800"]}',
        '{"drugs":[{"name":"\\ud800x"}]}',
    ],
)
def test_broken_values_get_a_422_not_a_500(make_build, tmp_path, body):
    built = make_build(standard(tmp_path / "data"))
    client = TestClient(create_app(built.out / DATABASE), raise_server_exceptions=False)

    reply = client.post("/count", content=body, headers={"content-type": "application/json"})

    assert reply.status_code == 422
