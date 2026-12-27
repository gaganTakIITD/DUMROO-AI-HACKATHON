"""Generic drug names."""

import pytest

from minicdp.drugs import generic_ingredients


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet", ["metformin"]),
        ("NDA020503 200 ACTUAT Albuterol 0.09 MG/ACTUAT Metered Dose Inhaler", ["albuterol"]),
        ("Acetaminophen 325 MG / oxyCODONE Hydrochloride 5 MG Oral Tablet",
         ["acetaminophen", "oxycodone"]),
        ("Acetaminophen/Hydrocodone", ["acetaminophen", "hydrocodone"]),
        ("Carbamazepine[Tegretol]", ["carbamazepine"]),
        ("Camila 28 Day Pack", ["norethindrone"]),
        ("24hr nicotine transdermal patch", ["nicotine"]),
        ("Vitamin B 12 5 MG/ML Injectable Solution", ["vitamin b12"]),
        ("ferrous sulfate 325 MG Oral Tablet", ["ferrous sulfate"]),
        ("Sodium Chloride 9 MG/ML Injectable Solution", ["sodium chloride"]),
        ("Glucophage 500 MG Oral Tablet", ["metformin"]),
        ("Mysterybrand 28 Day Pack", []),  # never guess
    ],
)  # fmt: skip
def test_generic_ingredients(description, expected):
    assert generic_ingredients(description) == expected
