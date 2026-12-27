"""HTTP query API. Run with `minicdp serve`; interactive docs at /docs."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException

from minicdp.query import (
    HISTORY,
    REFUSAL,
    CohortQuery,
    Grouping,
    Ledger,
    connect,
    count_patients,
    counts_by,
)


def create_app(database: Path) -> FastAPI:
    app = FastAPI(title="Mini Clinical Data Platform", version="1.0.0")
    db = connect(database)
    ledger = Ledger(db, database.parent / HISTORY)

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
