"""Plain English. A stand-in plays the model, so these test the checks around it."""

import pytest
from conftest import T2D, standard
from fastapi.testclient import TestClient

from minicdp.api import create_app
from minicdp.language import Catalogue, NotUnderstood, interpret
from minicdp.ollama import ModelUnavailable
from minicdp.pipeline import DATABASE

QUESTION = (
    "How many patients aged 18 or over when they started metformin, with type 2 diabetes, had at "
    "least one HbA1c above 5.7% after their first metformin date?"
)


def proposal(diagnoses=(), drugs=(), labs=(), cannot=()):
    return {
        "diagnoses": list(diagnoses),
        "drugs": [{"name": n, "min_age_at_first": a} for n, a in drugs],
        "labs": [
            {"test": t, "op": op, "value": v, "after_drug": after} for t, op, v, after in labs
        ],
        "cannot_express": list(cannot),
    }


RIGHT = proposal(["type 2 diabetes"], [("metformin", 18)], [("HbA1c", ">", 5.7, "metformin")])


@pytest.fixture
def built(make_build, tmp_path):
    return make_build(standard(tmp_path / "data"))


@pytest.fixture
def catalogue(built):
    with built.connect() as con:
        return Catalogue.load(con)


def read(catalogue, question, reply):
    return interpret(question, catalogue, lambda _: reply)


def test_research_question_becomes_the_research_query(catalogue):
    query = read(catalogue, QUESTION, RIGHT).query
    assert query.diagnoses == [T2D]
    assert [(d.name, d.min_age_at_first) for d in query.drugs] == [("metformin", 18)]
    assert [(x.code, x.op, x.value, x.after_first) for x in query.labs] == [
        ("4548-4", ">", 5.7, "metformin")
    ]


def test_the_words_of_the_question_beat_the_model_on_direction(catalogue):
    wrong = proposal(["diabetes"], [], [("HbA1c", ">=", 5.7, "")])
    found = read(catalogue, "Diabetes patients with at least one HbA1c above 5.7?", wrong)
    assert found.query.labs[0].op == ">"


@pytest.mark.parametrize(
    ("question", "reply", "why"),
    [
        ("How many diabetic patients on metformin?", proposal(["diabetes"]), "lost 'metformin'"),
        ("How many patients have diabetes?", proposal(["diabetes"], [("metformin", 0)]), "added"),
        ("Diabetes and HbA1c above 7?", proposal(["diabetes"]), "lost 'hba1c'"),
        ("Patients who started metformin at 40 or older?", proposal([], [("metformin", 0)]),
         "number 40"),
        ("Patients under 30 on metformin?", proposal([], [("metformin", 30)]), "not below"),
        ("How many female patients have diabetes?", proposal(["diabetes"]), "'female'"),
        ("Diabetics not on metformin?", proposal(["diabetes"]), "'not'"),
        ("How many patients have gout?", proposal(["gout"]), "too few patients"),
        ("How many patients are there?", proposal(), "found no"),
        ("Diabetes with HbA1c above 6 after metformin?",
         proposal(["diabetes"], [("metformin", 0)], [("hba1c", ">", 6, "")]), "after a drug"),
    ],
)  # fmt: skip
def test_nothing_is_dropped_or_guessed(catalogue, question, reply, why):
    with pytest.raises(NotUnderstood, match=why):
        read(catalogue, question, reply)


@pytest.mark.parametrize(
    "question",
    [
        "How many children have diabetes?",
        "How many elderly patients have diabetes?",
        "How many patients currently have diabetes?",
        "How many patients only have diabetes?",
        "How many patients from Boston have diabetes?",
        "How many diabetics don't smoke?",
        "Which diabetes patients are most common?",
    ],
)
def test_a_condition_we_do_not_understand_is_never_dropped(catalogue, question):
    """None of these may be answered as plain "patients with diabetes"."""
    with pytest.raises(NotUnderstood):
        read(catalogue, question, proposal(["diabetes"]))


@pytest.mark.parametrize(
    "question",
    [
        "How many patients were diagnosed with diabetes after starting metformin?",
        "How many patients had diabetes more than once?",
        "How many patients had metformin as their first drug?",
    ],
)
def test_plain_english_does_not_drop_order_or_repetition(make_build, tmp_path, question):
    built = make_build(standard(tmp_path / "data"))
    with built.connect() as con:
        catalogue = Catalogue.load(con)
    reply = {"diagnoses": [], "drugs": [], "labs": [], "cannot_express": []}
    reply["diagnoses" if "diabetes" in question else "drugs"] = (
        ["diabetes"] if "diabetes" in question else [{"name": "metformin", "min_age_at_first": 0}]
    )
    if "after starting" in question:
        reply["drugs"] = [{"name": "metformin", "min_age_at_first": 0}]

    with pytest.raises(NotUnderstood):
        interpret(question, catalogue, lambda _: reply)


def test_what_the_model_cannot_express_is_passed_on(catalogue):
    with pytest.raises(NotUnderstood, match="smoker"):
        read(catalogue, "How many smoker patients?", proposal(cannot=["smoker"]))


def test_ordinary_phrasing_still_gets_through(catalogue):
    question = "Please give me the number of people suffering from diabetes who take metformin."
    reply = proposal(["diabetes"], [("metformin", 0)])
    assert read(catalogue, question, reply).query.diagnoses == [T2D]


def test_ask_endpoint_answers_and_explains(built):
    client = TestClient(create_app(built.out / DATABASE, model=lambda _: RIGHT))
    body = client.post("/ask", json={"question": QUESTION}).json()
    assert body["patients"] == 25
    assert any("metformin" in line for line in body["understood_as"])
    assert "Ask the clinical dataset" in client.get("/").text


def test_ask_endpoint_says_why_not(built):
    def down(_):
        raise ModelUnavailable("Ollama is not reachable")

    client = TestClient(create_app(built.out / DATABASE, model=down))
    assert client.post("/ask", json={"question": QUESTION}).status_code == 503
    assert client.post("/ask", json={"question": "How many female patients?"}).status_code == 422


def test_example_questions_come_from_the_loaded_data(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    for row in folder.rows["conditions"]:
        row.update(CODE="195967001", DESCRIPTION="Asthma")
    for row in folder.rows["medications"]:
        row["DESCRIPTION"] = "Salbutamol 100 MCG Metered Dose Inhaler"
    built = make_build(folder)
    client = TestClient(create_app(built.out / DATABASE, model=lambda _: RIGHT))

    questions = [e["question"] for e in client.get("/examples").json()]

    assert questions[:2] == [
        "How many patients have asthma?",
        "How many patients with asthma take salbutamol?",
    ]
    assert not any("metformin" in q or "diabetes" in q for q in questions)
    with built.connect() as con:  # each one survives the checks it will face
        read(Catalogue.load(con), questions[1], proposal(["asthma"], [("salbutamol", 0)]))


def test_the_research_question_is_offered_when_the_data_can_answer_it(built):
    client = TestClient(create_app(built.out / DATABASE, model=lambda _: RIGHT))
    assert client.get("/examples").json()[0]["label"] == "The research question"


@pytest.mark.parametrize(
    ("question", "reply"),
    [
        ("Patients with all their HbA1c readings below 6?",
         proposal(labs=[("HbA1c", "<", 6, "")])),
        ("How many patients have HbA1c results that are all above 6?",
         proposal(labs=[("HbA1c", ">", 6, "")])),
        ("How many patients had a first HbA1c reading above 7?",
         proposal(labs=[("HbA1c", ">", 7, "")])),
        ("How many patients started metformin by age 50?", proposal(drugs=[("metformin", 50)])),
        ("How many patients started metformin at age 50?", proposal(drugs=[("metformin", 50)])),
        ("How many patients over 50 take metformin?", proposal(drugs=[("metformin", 50)])),
    ],
)  # fmt: skip
def test_a_narrower_question_is_never_answered_as_a_broader_one(catalogue, question, reply):
    with pytest.raises(NotUnderstood):
        read(catalogue, question, reply)


@pytest.mark.parametrize(
    "wording", ["at 50 or older", "when at least 50 years old", "over the age of 50", "at 50+"]
)
def test_age_at_first_dose_is_understood_when_the_words_say_so(catalogue, wording):
    question = f"How many patients started metformin {wording}?"
    found = read(catalogue, question, proposal(drugs=[("metformin", 50)]))
    assert found.query.drugs[0].min_age_at_first == 50
