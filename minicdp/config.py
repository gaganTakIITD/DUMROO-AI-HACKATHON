"""Every rule the pipeline applies, in one place, so it can be reviewed and changed."""

from __future__ import annotations

from dataclasses import dataclass, field

# Smallest number of patients that may ever be reported, and the number of patients
# that must share a piece of free text before it is allowed into the dataset.
MIN_COHORT = 10

# Ages above this are reported as this (HIPAA Safe Harbor groups 90 and over).
AGE_CAP = 90

# Records dated more than this many days after death are impossible. Smaller gaps are
# normal: death certificates and yearly quality-of-life summaries arrive late.
MAX_DAYS_AFTER_DEATH = 365

# Columns each file must have. Extra columns are allowed and take part in duplicate checks.
REQUIRED_COLUMNS = {
    "patients": (
        "Id", "BIRTHDATE", "DEATHDATE", "SSN", "DRIVERS", "PASSPORT", "FIRST", "LAST",
        "MAIDEN", "ADDRESS", "GENDER", "RACE", "ETHNICITY",
    ),
    "conditions": ("START", "STOP", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION"),
    "medications": ("START", "STOP", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION"),
    "observations": (
        "DATE", "PATIENT", "ENCOUNTER", "CODE", "DESCRIPTION", "VALUE", "UNITS", "TYPE",
    ),
}  # fmt: skip

# Demographic values that may be released. Anything else becomes "unknown".
ALLOWED_DEMOGRAPHICS = {
    "GENDER": ("F", "M"),
    "RACE": ("asian", "black", "hawaiian", "native", "other", "white"),
    "ETHNICITY": ("hispanic", "nonhispanic"),
}

DEMOGRAPHIC_SYNONYMS = {
    "GENDER": {"female": "F", "male": "M"},
    "ETHNICITY": {"nothispanic": "nonhispanic"},
}

# Free text longer than this is a note or a waveform, not a category, and is removed.
MAX_TEXT_LENGTH = 200

# ---------------------------------------------------------------- lab units

# Two spellings of the same unit. These apply to every test.
UNIT_ALIASES = {
    "[iU]/L": "U/L",
    "ng/dl": "ng/dL",
    "K/uL": "10*3/uL",
    "M/uL": "10*6/uL",
}


@dataclass(frozen=True)
class Lab:
    """Target unit and physically possible range of one LOINC test.

    Ranges are deliberately wide: they catch impossible values, not sick patients.
    """

    unit: str
    low: float
    high: float
    # other unit -> (factor, offset), so that target = value * factor + offset
    convert: dict[str, tuple[float, float]] = field(default_factory=dict)
    # Set only where the source is known to carry a wrong unit label: if converting by the
    # label gives an impossible result, try value * mislabel_factor instead.
    mislabel_factor: float | None = None


_G_PER_L = {"g/L": (0.1, 0.0)}
_CHOLESTEROL = {"mmol/L": (38.67, 0.0)}
_GLUCOSE = {"mmol/L": (18.016, 0.0)}
_CREATININE = {"umol/L": (1 / 88.42, 0.0)}

LABS: dict[str, Lab] = {
    "4548-4": Lab("%", 2, 25, {"mmol/mol": (0.09148, 2.152)}),  # HbA1c (IFCC -> NGSP)
    "2339-0": Lab("mg/dL", 10, 2000, _GLUCOSE),
    "2345-7": Lab("mg/dL", 10, 2000, _GLUCOSE),
    "2093-3": Lab("mg/dL", 20, 1000, _CHOLESTEROL),
    "2085-9": Lab("mg/dL", 0.5, 300, _CHOLESTEROL),
    "18262-6": Lab("mg/dL", 5, 800, _CHOLESTEROL),
    "2571-8": Lab("mg/dL", 10, 10000, {"mmol/L": (88.57, 0.0)}),
    "2160-0": Lab("mg/dL", 0.05, 100, _CREATININE),
    "38483-4": Lab("mg/dL", 0.05, 100, _CREATININE),
    "718-7": Lab("g/dL", 2, 25, _G_PER_L),  # haemoglobin
    "1751-7": Lab("g/dL", 0.5, 7, _G_PER_L),  # albumin
    # The Coherent files label these two the wrong way round (see docs/DESIGN.md).
    "2885-2": Lab("g/dL", 2, 15, _G_PER_L, mislabel_factor=0.1),  # total protein
    "10834-0": Lab("g/dL", 0.5, 10, _G_PER_L, mislabel_factor=1.0),  # globulin
    "33914-3": Lab("mL/min/{1.73_m2}", 0, 250, {"mL/min": (1.0, 0.0)}),  # eGFR
    "29463-7": Lab("kg", 0.2, 650, {"[lb_av]": (0.45359237, 0.0), "lb": (0.45359237, 0.0),
                                    "g": (0.001, 0.0)}),
    "8302-2": Lab("cm", 20, 275, {"m": (100.0, 0.0), "[in_i]": (2.54, 0.0), "in": (2.54, 0.0)}),
    "8310-5": Lab("Cel", 20, 46, {"[degF]": (5 / 9, -160 / 9), "degF": (5 / 9, -160 / 9)}),
    "39156-5": Lab("kg/m2", 5, 200),
    "8480-6": Lab("mm[Hg]", 30, 350),
    "8462-4": Lab("mm[Hg]", 10, 250),
    "8867-4": Lab("/min", 10, 350),
}  # fmt: skip

# Units the rules above know about; never mistaken for a patient's name.
KNOWN_UNITS = frozenset({lab.unit for lab in LABS.values()} | set(UNIT_ALIASES.values()))

# Scores that may legitimately be below zero.
MAY_BE_NEGATIVE = ("38265-5",)  # bone density T-score

# ---------------------------------------------------------------- audit rules

# rule id -> (action, why). "reject"/"remove" drop the row; "repair" changes it; "flag" keeps it.
RULES: dict[str, tuple[str, str]] = {
    "patient.blank_id": ("reject", "Patient row has no Id"),
    "patient.duplicate_row": ("remove", "Exact repeat of an earlier patient row"),
    "patient.conflicting_id": ("reject", "Rows share an Id but disagree, so none is trusted"),
    "patient.bad_birthdate": ("reject", "Birth date blank, not real, in the future or 130+ years"),
    "patient.bad_deathdate": ("repair", "Death date not real or before birth; blanked"),
    "patient.shared_ssn": ("flag", "SSN also on another patient; kept as separate people"),
    "patient.unknown_value": ("repair", "Unrecognised sex, race or ethnicity; set to unknown"),
    "row.identifier_in_code": ("reject", "Code or numeric value is a patient identifier"),
    "row.malformed": ("reject", "Wrong number of columns or unreadable text"),
    "row.empty_line": ("remove", "Empty line"),
    "row.multiline": ("flag", "Line of a quoted field that spans lines; read as one row"),
    "row.swallowed": (
        "reject",
        "A quoted field holds whole rows, usually because of a stray quote",
    ),
    "row.duplicate": ("remove", "Exact repeat of an earlier row"),
    "row.blank_patient": ("reject", "No patient on the row"),
    "row.unknown_patient": ("reject", "No usable row for this patient in patients.csv"),
    "row.rejected_patient": ("reject", "Patient's own row was rejected"),
    "row.bad_code": ("reject", "Code blank or not shaped like a code"),
    "row.bad_date": ("reject", "Date blank or not a real calendar date"),
    "row.before_birth": ("reject", "Dated before the patient was born"),
    "row.future_date": ("reject", "Dated after the day the pipeline ran"),
    "row.long_after_death": ("reject", "Dated more than a year after death"),
    "row.after_death": ("flag", "Dated within a year after death (certificates, summaries)"),
    "stop.invalid": ("repair", "Stop date not real, or over a year ahead; blanked"),
    "stop.before_start": ("repair", "Stop is before start; stop blanked, start kept"),
    "med.name_from_code": ("repair", "Blank drug name taken from other rows with the same code"),
    "med.blank_code": ("flag", "No code, but the name says which drug; kept"),
    "med.same_start": ("flag", "Same patient, drug and start as another row; both kept"),
    "med.unmapped_drug": ("flag", "No generic name could be derived; kept without one"),
    "obs.blank_value": ("reject", "Result has no value"),
    "obs.not_numeric": ("reject", "Numeric test with a value that is not a number"),
    "obs.unknown_unit": ("reject", "Unit missing or not convertible to the test's unit"),
    "obs.implausible": ("reject", "Value is physically impossible"),
    "obs.unit_converted": ("repair", "Converted to the test's unit"),
    "obs.unit_renamed": ("repair", "Unit respelled to the test's unit (same size)"),
    "obs.unit_mislabelled": ("repair", "Labelled unit gives an impossible value; rescaled"),
    "obs.conflicting": ("flag", "Same patient, test and time with different values; all kept"),
    "obs.text_suppressed": ("repair", f"Long, or shared by under {MIN_COHORT} patients; removed"),
    "text.name_suppressed": ("repair", f"Name used for under {MIN_COHORT} patients; removed"),
    "text.identifier": ("repair", "Text contained a patient identifier; removed"),
}


FILES = ("patients", "conditions", "medications", "observations")


def files_for(rule: str) -> tuple[str, ...]:
    """The files a rule is applied to, so the report can show "0 rows" as well as counts."""
    if rule in ("row.malformed", "row.empty_line", "row.multiline", "row.swallowed"):
        return FILES
    events = FILES[1:]
    return {
        "patient": FILES[:1],
        "row": events,
        "text": events,
        "stop": ("conditions", "medications"),
        "med": ("medications",),
        "obs": ("observations",),
    }[rule.split(".")[0]]
