"""Pseudonyms, date shifting, free-text screening and the final leak check."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from collections.abc import Iterable
from pathlib import Path

import duckdb

KEY_ENV = "MINICDP_KEY"
PSEUDONYM = re.compile(r"[PE][0-9a-f]{20}")
_TOKEN = re.compile(r"[\w-]+")


def load_key(key_file: Path) -> bytes:
    """The secret behind every made-up id and date shift.

    Same key, same ids: keep it to make rebuilds consistent, and never share it with
    researchers. Taken from $MINICDP_KEY if set, otherwise created once in key_file.
    """
    if value := os.environ.get(KEY_ENV):
        return value.encode()
    if not key_file.exists():
        key_file.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            handle.write(secrets.token_hex(32))
    key = key_file.read_text().strip()
    if len(key) < 32:
        raise ValueError(f"{key_file} is too short to be a key; delete it to make a new one")
    return key.encode()


class Pseudonymizer:
    """Keyed hashes (HMAC-SHA256): stable for one key, not reversible or guessable without it."""

    def __init__(self, key: bytes) -> None:
        self._key = key

    def _digest(self, purpose: str, raw: str) -> str:
        return hmac.new(self._key, f"{purpose}:{raw}".encode(), hashlib.sha256).hexdigest()

    def patient(self, raw: str) -> str:
        return "P" + self._digest("patient", raw)[:20]

    def encounter(self, raw: str) -> str:
        return "E" + self._digest("encounter", raw)[:20]

    def shift_days(self, raw: str) -> int:
        """1 to 365 days into the past, the same for all of one patient's records."""
        return -(1 + int(self._digest("shift", raw)[:8], 16) % 365)


class Identifiers:
    """Everything in the raw files that could point at a person."""

    def __init__(self, con: duckdb.DuckDBPyConnection) -> None:
        def column(sql: str) -> set[str]:
            return {value.casefold() for (value,) in con.execute(sql).fetchall() if value}

        # Matched as whole words.
        self.words = column(
            """
            SELECT unnest([Id, SSN, DRIVERS, PASSPORT]) FROM raw_patients
            UNION SELECT ENCOUNTER FROM raw_conditions
            UNION SELECT ENCOUNTER FROM raw_medications
            UNION SELECT ENCOUNTER FROM raw_observations
            UNION SELECT PATIENT FROM raw_observations
            UNION SELECT PATIENT FROM raw_medications
            UNION SELECT PATIENT FROM raw_conditions
            """
        )
        names = column("SELECT unnest([FIRST, LAST, MAIDEN]) FROM raw_patients")
        self.words |= {n for n in names if len(n) >= 3}
        # Matched anywhere in the text.
        self.phrases = {a for a in column("SELECT ADDRESS FROM raw_patients") if len(a) >= 6}

    def found_in(self, text: str) -> bool:
        lowered = text.casefold()
        if any(token in self.words for token in _TOKEN.findall(lowered)):
            return True
        return any(phrase in lowered for phrase in self.phrases)

    def leaks(self, texts: Iterable[str]) -> int:
        """How many of the texts contain an identifier."""
        return sum(self.found_in(text) for text in texts)
