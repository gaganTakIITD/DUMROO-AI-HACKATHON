"""HTTP query API. Run with `minicdp serve`: a question box at /, interactive docs at /docs."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from minicdp.config import MIN_COHORT
from minicdp.language import (
    Catalogue,
    Model,
    NotUnderstood,
    examples,
    interpret,
)
from minicdp.ollama import ModelUnavailable, ask_ollama
from minicdp.query import (
    HISTORY,
    REFUSAL,
    CohortQuery,
    Grouping,
    Ledger,
    connect,
    count_patients,
    counts_by,
    matching_patients,
)

PAGE = Path(__file__).with_name("ask.html")


def _printable(value: object) -> str:
    """Text that can always be encoded; a lone surrogate would otherwise cause a 500."""
    return str(value).encode("utf-8", "replace").decode()


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=5, max_length=500)

    @field_validator("question")
    @classmethod
    def valid_text(cls, value: str) -> str:
        return _printable(value)


def create_app(database: Path, model: Model = ask_ollama) -> FastAPI:
    app = FastAPI(title="Mini Clinical Data Platform", version="1.0.0")
    db = connect(database)
    ledger = Ledger(db, database.parent / HISTORY)
    with db.cursor() as cursor:
        catalogue = Catalogue.load(cursor)

        def shared(code: str, drug: str) -> bool:
            query = CohortQuery.model_validate({"diagnoses": [code], "drugs": [{"name": drug}]})
            return len(matching_patients(cursor, query)) >= MIN_COHORT

        suggestions = examples(catalogue, shared)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, error: RequestValidationError) -> JSONResponse:
        # The input is not echoed back: NaN cannot be written as JSON.
        detail = [
            {"loc": [_printable(p) for p in e["loc"]], "msg": _printable(e["msg"])}
            for e in error.errors()
        ]
        return JSONResponse({"detail": detail}, status_code=422)

    @app.get("/", include_in_schema=False, response_class=HTMLResponse)
    def page() -> str:
        return PAGE.read_text(encoding="utf-8")

    @app.get("/examples", include_in_schema=False)
    def example_questions() -> list[dict[str, str]]:
        return suggestions

    @app.post("/ask", response_model=None)
    def ask(body: Question) -> dict | JSONResponse:
        """A question in plain English. A local model reads it; the usual rules apply."""
        try:
            found = interpret(body.question, catalogue, model)
        except NotUnderstood as error:
            return JSONResponse({"problems": error.problems}, status_code=422)
        except ModelUnavailable as error:
            return JSONResponse({"problems": [str(error)]}, status_code=503)
        answer = {"understood_as": found.understood_as, "query": found.query.model_dump()}
        with db.cursor() as cursor:
            patients = count_patients(cursor, found.query, ledger)
        if patients is None:
            return JSONResponse({"detail": REFUSAL, **answer}, status_code=403)
        return {"patients": patients, **answer}

    @app.post("/count")
    def count(query: CohortQuery) -> dict[str, int]:
        """Number of patients matching every criterion, or 403 if unsafe to release."""
        with db.cursor() as cursor:
            patients = count_patients(cursor, query, ledger)
        if patients is None:
            raise HTTPException(status_code=403, detail=REFUSAL)
        return {"patients": patients}

    @app.get("/counts/{grouping}")
    def grouped(grouping: Grouping) -> list[dict]:
        """Rounded-down patient numbers per diagnosis, drug or lab test."""
        with db.cursor() as cursor:
            return counts_by(cursor, grouping)

    return app
