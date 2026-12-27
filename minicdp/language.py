"""Plain English -> a query, using a small model that runs locally in Ollama.

The model proposes, plain code checks:
- the model reads only the question. It never sees patient data, codes or the dataset;
- names are looked up in the catalogue (groups of 10 or more) by ordinary code;
- nothing in the question may get lost. Every word must be accounted for: a medical term
  that made it into the query, a number that was used, or ordinary filler. Anything else
  ("children", "currently", "from Boston") is refused rather than silently dropped.
A wrong answer that looks right is worse than "I can't answer that".
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import duckdb
from pydantic import ValidationError

from minicdp.query import CohortQuery, Grouping, counts_by

DEFAULT_MODEL = "qwen3:4b-instruct-2507-q4_K_M"
DEFAULT_HOST = "http://127.0.0.1:11434"

SCHEMA = {
    "type": "object",
    "properties": {
        "diagnoses": {"type": "array", "items": {"type": "string"}},
        "drugs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "min_age_at_first": {"type": "integer"},
                },
                "required": ["name", "min_age_at_first"],
            },
        },
        "labs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "test": {"type": "string"},
                    "op": {"type": "string", "enum": [">", ">=", "<", "<="]},
                    "value": {"type": "number"},
                    "after_drug": {"type": "string"},
                },
                "required": ["test", "op", "value", "after_drug"],
            },
        },
        "cannot_express": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["diagnoses", "drugs", "labs", "cannot_express"],
}

SYSTEM = """You turn one question about counting patients into JSON. Copy names as the \
question says them. Never add anything the question does not say.
- diagnoses: diseases the patients have.
- drugs: medicines the patients take. min_age_at_first: the youngest age allowed when they \
started it, else 0.
- labs: test results. op is > for above/over/higher than, >= for at least, < for below/under, \
<= for at most. after_drug: the medicine the result must come after, else "".
- cannot_express: any condition that does not fit the fields above, such as sex, race, \
"not", "without", "or", averages, dates or time windows.

Question: How many people with asthma started aspirin at 40 or older?
{"diagnoses":["asthma"],"drugs":[{"name":"aspirin","min_age_at_first":40}],"labs":[],\
"cannot_express":[]}
Question: Count patients on warfarin whose potassium was at least 5 after they began it
{"diagnoses":[],"drugs":[{"name":"warfarin","min_age_at_first":0}],"labs":[{"test":\
"potassium","op":">=","value":5,"after_drug":"warfarin"}],"cannot_express":[]}
Question: How many men with anemia do not smoke?
{"diagnoses":["anemia"],"drugs":[],"labs":[],"cannot_express":["men","do not smoke"]}"""

# Everyday names -> the code (or ingredient) used in the data.
SYNONYMS = {
    "diagnoses": {
        "type 2 diabetes": "44054006", "type ii diabetes": "44054006", "t2d": "44054006",
        "type 2 diabetes mellitus": "44054006", "diabetes mellitus": "44054006",
        "diabetes": "44054006", "diabetic": "44054006", "diabetics": "44054006",
        "afib": "49436004", "a fib": "49436004",
        "prediabetic": "15777000", "high blood pressure": "59621000",
        "hypertensive": "59621000", "heart attack": "22298006",
        "high cholesterol": "55822004", "obesity": "162864005", "obese": "162864005",
        "coronary artery disease": "53741008", "alzheimers": "26929004",
    },
    "drugs": {"paracetamol": "acetaminophen", "glucophage": "metformin"},
    "labs": {
        "hba1c": "4548-4", "a1c": "4548-4", "hemoglobin a1c": "4548-4",
        "haemoglobin a1c": "4548-4", "ldl": "18262-6", "ldl cholesterol": "18262-6",
        "hdl": "2085-9", "hdl cholesterol": "2085-9", "total cholesterol": "2093-3",
        "triglycerides": "2571-8", "systolic blood pressure": "8480-6",
        "systolic pressure": "8480-6", "systolic": "8480-6",
        "diastolic blood pressure": "8462-4", "diastolic pressure": "8462-4",
        "diastolic": "8462-4", "bmi": "39156-5", "body mass index": "39156-5",
        "body weight": "29463-7", "weight": "29463-7", "height": "8302-2",
        "heart rate": "8867-4", "egfr": "33914-3",
    },
}  # fmt: skip

# Wording the query language has no field for.
_CANNOT = re.compile(
    r"\b(male|female|males|females|men|man|women|woman|sex|gender|race|ethnicity|white|black|"
    r"asian|hispanic|without|not|no|never|neither|nor|or|either|except|excluding|average|mean|"
    r"median|between|before|within|until|during|while|younger|dead|died|death|deceased|alive|list|"
    r"names?|how often|how long)\b|\b(aged?|ages) (under|below|less than)\b|\bunder (the )?age\b"
    r"|\bmore than (once|one)\b|\bfirst (drug|medicine|medication|diagnosis)\b"
)
# Phrases that contain those words but are fine.
_HARMLESS = re.compile(r"\bor (over|older|more|above|greater|higher)\b|\bwhite blood\b|\bno\. of\b")


Op = Literal[">", ">=", "<", "<="]

# Words that fix the direction of a comparison, so the model cannot quietly flip one.
# Checked in this order: "no more than" must win over "more than".
_BEFORE: dict[Op, str] = {
    "<=": r"at most|up to|no more than|<=|\u2264",
    ">=": r"at least|no less than|>=|\u2265",
    ">": r"above|over|higher than|greater than|more than|exceed(?:s|ed|ing)?|>",
    "<": r"below|under|less than|lower than|younger than|<",
}
_AFTER = r"(?:years? )?(?:of age )?or (?:higher|more|above|over|greater|older)|and (?:above|over)"


# Words that carry no condition of their own. Anything not here, not a number and not part of
# a term in the query is something we did not understand. So: no negations, no time words,
# no groups of people, nothing that narrows a count.
_FILLER = frozenset("""
a all also among an and any are as at be been began both begin begun being by can condition
count date diagnosed did disease disorder do does ever find first folks following for from get
give go going got had has have having how i in initiated is it its later level levels many me
medication medicine my need number of on once one or patient patients people person persons
please ppl prescribed reading readings receive received receiving record recorded result results
s show showed shows since start started starting starts suffer suffering suffers take taken
takes taking tell test tests than that the their them then there they those time to took total
use used user users uses using value values was went were what whats when who whom whose with
you above below over under higher lower greater less more least older age aged old year years
after""".split())  # fmt: skip


class NotUnderstood(Exception):
    """The question cannot be turned into a query we are sure of."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


class ModelUnavailable(Exception):
    """Ollama is not running, or the model is not installed."""


Model = Callable[[str], dict]


def ask_ollama(question: str) -> dict:
    """Send the question to the local model and return its JSON."""
    host = os.environ.get("OLLAMA_HOST", DEFAULT_HOST)
    host = host if "://" in host else f"http://{host}"
    name = os.environ.get("MINICDP_MODEL", DEFAULT_MODEL)
    body = {
        "model": name,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"Question: {question}"},
        ],
        "format": SCHEMA,
        "stream": False,
        "think": False,
        "keep_alive": "30m",
        "options": {"temperature": 0, "num_predict": 400},
    }
    request = urllib.request.Request(
        f"{host}/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    # No proxy: the model is local and the question should not leave the machine.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=180) as response:
            reply = json.load(response)
        return json.loads(reply["message"]["content"])
    except urllib.error.HTTPError as error:
        raise ModelUnavailable(
            f"Ollama could not run '{name}' (HTTP {error.code}). Try: ollama pull {name}"
        ) from error
    except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
        if isinstance(getattr(error, "reason", error), TimeoutError):
            raise ModelUnavailable(
                "The model took more than 3 minutes. Close other work using it and try again."
            ) from error
        raise ModelUnavailable(
            f"Ollama is not reachable at {host}. Install it from https://ollama.com/download, "
            f"then run: ollama pull {name}"
        ) from error
    except (json.JSONDecodeError, KeyError) as error:
        raise NotUnderstood(["The model did not return a usable answer; try rewording."]) from error


def _plain(text: str) -> str:
    """Lower case, no punctuation, no SNOMED suffixes such as "(disorder)"."""
    text = re.sub(r"\((disorder|finding|procedure)\)", " ", text.lower()).replace("'", "")
    return " ".join(re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", text))


@dataclass(frozen=True)
class Catalogue:
    """What can be asked about: names and codes of groups with 10 or more patients."""

    names: dict[str, dict[str, str]]  # kind -> code -> display name

    @classmethod
    def load(cls, con: duckdb.DuckDBPyConnection) -> Catalogue:
        kinds: tuple[Grouping, ...] = ("diagnoses", "drugs", "labs")
        return cls(
            {k: {r["code"]: r["name"] or r["code"] for r in counts_by(con, k)} for k in kinds}
        )

    def phrases(self, kind: str) -> dict[str, str]:
        """Every phrase that means something of this kind -> its code."""
        found = {_plain(name): code for code, name in self.names[kind].items()}
        found |= {k: v for k, v in SYNONYMS[kind].items() if v in self.names[kind]}
        return found

    def find(self, kind: str, said: str) -> str:
        """The code meant by what the question said, or explain why there is none."""
        term = re.sub(r"^(a|an|the) | (test|level|levels|reading)$", "", _plain(said))
        phrases = self.phrases(kind)
        if term in phrases:
            return phrases[term]
        words = set(term.split())
        close = sorted({code for p, code in phrases.items() if words <= set(p.split())})
        if words and len(close) == 1:
            return close[0]
        label = {"diagnoses": "diagnosis", "drugs": "drug", "labs": "lab test"}[kind]
        if words and close:
            options = ", ".join(self.names[kind][c] for c in close[:5])
            raise NotUnderstood([f"Which {label} is '{said}'? For example: {options}."])
        raise NotUnderstood(
            [f"I don't know the {label} '{said}', or too few patients have it to report."]
        )

    def mentioned(self, question: str) -> list[tuple[str, str, str]]:
        """(phrase, kind, code) for every known term in the question, longest first."""
        known = [(p, k, c) for k in self.names for p, c in self.phrases(k).items()]
        text, found = f" {_plain(question)} ", []
        for phrase, kind, code in sorted(known, key=lambda item: -len(item[0])):
            if len(phrase) > 2 and f" {phrase} " in text:
                found.append((phrase, kind, code))
                text = text.replace(f" {phrase} ", " | ")
        return found


@dataclass(frozen=True)
class Interpretation:
    query: CohortQuery
    understood_as: list[str]


def _check_wording(question: str) -> list[str]:
    text = _HARMLESS.sub(" ", question.lower())
    return sorted({match.group(0).strip() for match in _CANNOT.finditer(text)})


def _numbers(question: str) -> set[float]:
    """Numbers that are conditions, ignoring the ones inside names (type 2, A1c, B12)."""
    text = re.sub(r"\btype (1|2)\b|\b[a-z]+-?\d+[a-z]*\b", " ", question.lower())
    return {float(n) for n in re.findall(r"\d+(?:\.\d+)?", text.replace(",", ""))}


def _direction(question: str, number: float) -> Op | None:
    """The comparison the question itself asks for next to this number, if it says."""
    text = question.lower().replace(",", "")
    value = rf"(?<![\d.]){number:g}(?:\.0+)?(?![\d.])"
    if re.search(rf"{value}\s*%?\s*(?:{_AFTER})", text):
        return ">="
    for op, words in _BEFORE.items():
        if re.search(rf"(?:{words})\s+(?:the age of\s+)?(?:an? )?{value}", text):
            return op
    return None


def _apply_wording(question: str, query: CohortQuery) -> list[str]:
    """Where the question's own words settle a comparison, they win over the model."""
    problems = []
    for drug in query.drugs:
        if drug.min_age_at_first and _direction(question, drug.min_age_at_first) in ("<", "<="):
            problems.append("I can only count people at or above an age, not below it.")
    for lab in query.labs:
        if asked := _direction(question, lab.value):
            lab.op = asked
    return problems


def _describe(query: CohortQuery, catalogue: Catalogue) -> list[str]:
    """The query in plain words, so the asker can check it."""
    words = {">": "above", ">=": "at least", "<": "below", "<=": "at most"}
    lines = [f"have {catalogue.names['diagnoses'][c]} (SNOMED {c})" for c in query.diagnoses]
    for drug in query.drugs:
        age = drug.min_age_at_first
        lines.append(f"took {drug.name}" + (f", starting at age {age} or over" if age else ""))
    for lab in query.labs:
        lines.append(
            f"had {catalogue.names['labs'][lab.code]} (LOINC {lab.code}) {words[lab.op]} "
            f"{lab.value:g}" + (f", after starting {lab.after_first}" if lab.after_first else "")
        )
    return lines


def _build(proposal: dict, catalogue: Catalogue) -> CohortQuery:
    diagnoses = [catalogue.find("diagnoses", said) for said in proposal.get("diagnoses", [])]
    drugs = []
    for item in proposal.get("drugs", []):
        name = catalogue.find("drugs", item["name"])
        age = item.get("min_age_at_first") or 0
        drugs.append({"name": name, "min_age_at_first": age})
    labs = []
    for item in proposal.get("labs", []):
        code = catalogue.find("labs", item["test"])
        after = catalogue.find("drugs", item["after_drug"]) if item.get("after_drug") else None
        labs.append({"code": code, "op": item["op"], "value": item["value"],
                     "after_first": after})  # fmt: skip
    # Small models sometimes repeat a condition; a repeat changes nothing, so keep one.
    drugs = list({tuple(d.items()): d for d in drugs}.values())
    labs = list({tuple(x.items()): x for x in labs}.values())
    try:
        found = {"diagnoses": list(dict.fromkeys(diagnoses)), "drugs": drugs, "labs": labs}
        query = CohortQuery.model_validate(found)
    except ValidationError as error:
        problems = []
        for detail in error.errors():
            if "min_age_at_first" in detail["loc"]:
                problems.append("Ages can only be 18, 30, 40, 50, 60, 65, 70 or 80.")
            else:
                problems.append(detail["msg"])
        raise NotUnderstood(problems) from error
    return query


def _unexplained(question: str, query: CohortQuery, catalogue: Catalogue) -> list[str]:
    """Words that are neither filler, numbers, nor part of a term in the query."""
    in_query = {
        "diagnoses": set(query.diagnoses),
        "drugs": {d.name for d in query.drugs},
        "labs": {x.code for x in query.labs},
    }
    known = {
        word
        for kind, codes in in_query.items()
        for phrase, code in catalogue.phrases(kind).items()
        if code in codes
        for word in phrase.split()
    }
    return [
        word
        for word in _plain(question).split()
        if word not in known and word not in _FILLER and not re.fullmatch(r"[0-9.]+", word)
    ]


def _check_nothing_lost(question: str, query: CohortQuery, catalogue: Catalogue) -> list[str]:
    """Problems if the query dropped or invented something from the question."""
    problems = []
    in_query = {
        "diagnoses": set(query.diagnoses),
        "drugs": {d.name for d in query.drugs},
        "labs": {x.code for x in query.labs},
    }
    mentioned = catalogue.mentioned(question)
    for phrase, kind, code in mentioned:
        if code not in in_query[kind]:
            problems.append(f"I lost '{phrase}' from your question; try rewording.")
    said = {(kind, code) for _, kind, code in mentioned}
    for kind, codes in in_query.items():
        for code in codes:
            words = {w for p, c in catalogue.phrases(kind).items() if c == code for w in p.split()}
            if (kind, code) not in said and not words & set(_plain(question).split()):
                problems.append(f"I added something you did not ask about ({code}).")
    used = {float(d.min_age_at_first) for d in query.drugs} | {x.value for x in query.labs}
    for number in sorted(_numbers(question) - used):
        problems.append(f"I could not use the number {number:g} from your question.")
    asks_after = bool(re.search(r"\b(after|since|following|later|once)\b", question.lower()))
    has_after = any(x.after_first for x in query.labs)
    if asks_after != has_after:  # also "diagnosed after starting X", which has no lab
        problems.append(
            "I can only count lab results after a drug was started, not other sequences; "
            "please reword."
        )
    if not (query.diagnoses or query.drugs or query.labs):
        problems.append("I found no diagnosis, drug or lab result to count.")
    return problems


_RESEARCH_QUESTION = (
    "How many patients aged 18 or over when they started metformin, with type 2 diabetes, had at "
    "least one HbA1c above 5.7% after their first metformin date?"
)


def _askable(catalogue: Catalogue, kind: str) -> list[tuple[str, str]]:
    """(code, name), commonest first, for names that can be asked about and understood again."""
    found = []
    for code, name in catalogue.names[kind].items():
        name = re.sub(r" \((disorder|finding|procedure)\)", "", name)
        if re.fullmatch(r"[A-Za-z][A-Za-z' -]*", name) and not _check_wording(name):
            found.append((code, name if kind == "drugs" else name[0].lower() + name[1:]))
    return found


def examples(catalogue: Catalogue, shared: Callable[[str, str], bool]) -> list[dict[str, str]]:
    """Example questions built from the loaded data, so they fit any folder.

    `shared(diagnosis, drug)` says whether enough patients have both to be worth offering.
    """
    found = []
    names = catalogue.names
    if (
        "44054006" in names["diagnoses"]
        and "metformin" in names["drugs"]
        and "4548-4" in names["labs"]
    ):
        found.append({"label": "The research question", "question": _RESEARCH_QUESTION})
    diagnoses, drugs = _askable(catalogue, "diagnoses"), _askable(catalogue, "drugs")
    if not diagnoses:
        return found
    first = diagnoses[0][1]
    question = f"How many patients have {first}?"
    found.append({"label": first.capitalize(), "question": question})
    pairs = ((c, d, n) for c, n in diagnoses[:5] for d, _ in drugs[:5])
    if pair := next(((n, d) for c, d, n in pairs if shared(c, d)), None):
        question = f"How many patients with {pair[0]} take {pair[1]}?"
        found.append({"label": f"{pair[0].capitalize()} + {pair[1]}", "question": question})
    cannot = f"How many female patients have {first}?"
    found.append({"label": "One it can't answer", "question": cannot})
    return found


def interpret(question: str, catalogue: Catalogue, model: Model = ask_ollama) -> Interpretation:
    """Turn a question into a query, or raise NotUnderstood with the reasons."""
    if wording := _check_wording(question):
        quoted = ", ".join(f"'{w}'" for w in wording)
        raise NotUnderstood([f"I can't count by {quoted}. Only diagnoses, drugs, lab results "
                             "and age at first dose, all combined with 'and'."])  # fmt: skip
    proposal = model(question)
    if extra := proposal.get("cannot_express"):
        raise NotUnderstood([f"I can't express: {', '.join(map(str, extra))}."])
    query = _build(proposal, catalogue)
    problems = _apply_wording(question, query)
    problems += _check_nothing_lost(question, query, catalogue)
    if words := _unexplained(question, query, catalogue):
        quoted = ", ".join(f"'{w}'" for w in dict.fromkeys(words))
        problems.append(f"I don't understand {quoted} in your question, so I won't guess.")
    if problems:
        raise NotUnderstood(problems)
    return Interpretation(query, _describe(query, catalogue))
