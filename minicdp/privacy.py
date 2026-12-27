"""Pseudonyms, date shifting and recognising identifiers in text."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from pathlib import Path

import duckdb

from minicdp import config

KEY_ENV = "MINICDP_KEY"
MIN_KEY_LENGTH = 32
PSEUDONYM = re.compile(r"[PE][0-9a-f]{20}")
_WORD = re.compile(r"[^\W_]+")  # punctuation, hyphens and underscores all separate words
_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_NAME_PARTICLES = frozenset({"van", "von", "del", "den", "der", "the"})


def load_key(key_file: Path) -> bytes:
    """The secret behind every made-up id and date shift.

    Same key, same ids: keep it to make rebuilds consistent, and never share it with
    researchers. Taken from $MINICDP_KEY if set, otherwise created once in key_file.
    """
    if value := os.environ.get(KEY_ENV):
        if len(value) < MIN_KEY_LENGTH:
            raise ValueError(f"{KEY_ENV} must be at least {MIN_KEY_LENGTH} characters")
        return value.encode()
    if not key_file.exists():
        key_file.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(secrets.token_hex(32))
    key = key_file.read_text(encoding="utf-8").strip()
    if len(key) < MIN_KEY_LENGTH:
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


def _words(text: str) -> tuple[str, ...]:
    return tuple(_WORD.findall(text.casefold()))


class Identifiers:
    """Everything in the raw files that could point at a person, and a way to spot it.

    Three kinds, matched differently:
    - ids (SSN, licence, passport, patient and encounter ids): anywhere, ignoring
      punctuation, so "MRN-999-00-0001" and "SSN999000001" are both caught;
    - names and addresses: as whole words in order ("O'Brien", "De La Cruz");
    - plain alphabetic names on their own ("White"): only in free text, because they also
      collide with ordinary vocabulary.
    """

    def __init__(self) -> None:
        self._ids: dict[int, set[str]] = {}
        self._phrases: set[tuple[str, ...]] = set()
        self._plain_names: set[tuple[str, ...]] = set()

    def add_id(self, value: str) -> None:
        squashed = "".join(_words(value))
        if len(squashed) >= 6 and any(ch.isdigit() for ch in squashed):
            self._ids.setdefault(len(squashed), set()).add(squashed)

    def add_name(self, value: str) -> None:
        words = _words(value)
        parts = [(w,) for w in words if len(w) >= 3 and w not in _NAME_PARTICLES]
        for phrase in [words, *parts]:
            if sum(map(len, phrase)) < 3:
                continue
            unmistakable = len(phrase) > 1 or any(ch.isdigit() for ch in phrase[0])
            (self._phrases if unmistakable else self._plain_names).add(phrase)

    def add_full_name(self, first: str, last: str) -> None:
        if (a := _words(first)) and (b := _words(last)):
            self._phrases.update((a + b, b + a))

    def add_address(self, value: str) -> None:
        if len(words := _words(value)) > 1:
            self._phrases.add(words)

    def found_in(self, text: str, plain_names: bool = True) -> bool:
        words = _words(text)
        squashed = "".join(words)
        for length, ids in self._ids.items():
            if any(squashed[i : i + length] in ids for i in range(len(squashed) - length + 1)):
                return True
        phrases = self._phrases | self._plain_names if plain_names else self._phrases
        lengths = {len(p) for p in phrases}
        return any(words[i : i + n] in phrases for n in lengths for i in range(len(words) - n + 1))


def collect_identifiers(
    con: duckdb.DuckDBPyConnection, rejected_patient_lines: list[str]
) -> Identifiers:
    found = Identifiers()
    for patient_id, ssn, drivers, passport, first, last, maiden, address in con.execute(
        "SELECT Id, SSN, DRIVERS, PASSPORT, FIRST, LAST, MAIDEN, ADDRESS FROM raw_patients"
    ).fetchall():
        for value in (patient_id, ssn, drivers, passport):
            found.add_id(value or "")
        for value in (first, last, maiden):
            found.add_name(value or "")
        for surname in (last, maiden):
            found.add_full_name(first or "", surname or "")
        found.add_address(address or "")

    # Ids seen only in the event files. Only real id shapes: a junk value such as "never"
    # in an ENCOUNTER column must not turn an ordinary word into an "identifier".
    for table in ("conditions", "medications", "observations"):
        for column in ("PATIENT", "ENCOUNTER"):
            for (value,) in con.execute(
                f"SELECT DISTINCT {column} FROM raw_{table} "
                f"WHERE regexp_full_match({column}, '{_UUID}')"
            ).fetchall():
                found.add_id(value)

    # An unreadable patient line still names someone. Which field is which is unknown, so
    # treat every field as a possible id or name (except the demographic words).
    categories = {v.casefold() for values in config.ALLOWED_DEMOGRAPHICS.values() for v in values}
    for line in rejected_patient_lines:
        for value in (part.strip().strip('"') for part in re.split(r"[,\r\n]", line)):
            if value.casefold() not in categories:
                found.add_id(value)
                if not any(ch.isdigit() for ch in value) or value.isalnum():
                    found.add_name(value)
    return found
