"""Turn an RxNorm-style description into generic ingredient names.

"24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet" -> ["metformin"]

This works offline from the text, with a table for brand-only names. It returns [] rather
than guess when a name cannot be derived, and the pipeline flags those rows. Every
mapping made is written to out/drug_names.csv so a person can check it.
"""

from __future__ import annotations

import re

_ETHINYL = "ethinyl estradiol"
BRANDS: dict[str, tuple[str, ...]] = {
    "camila": ("norethindrone",),
    "errin": ("norethindrone",),
    "jolivette": ("norethindrone",),
    "estrostep fe": (_ETHINYL, "norethindrone"),
    "norinyl": ("mestranol", "norethindrone"),
    "levora": (_ETHINYL, "levonorgestrel"),
    "seasonique": (_ETHINYL, "levonorgestrel"),
    "natazia": ("dienogest", "estradiol valerate"),
    "yaz": ("drospirenone", _ETHINYL),
    "trinessa": (_ETHINYL, "norgestimate"),
    "ortho tri-cyclen": (_ETHINYL, "norgestimate"),
    "kyleena": ("levonorgestrel",),
    "liletta": ("levonorgestrel",),
    "mirena": ("levonorgestrel",),
    "nuvaring": (_ETHINYL, "etonogestrel"),
    "pulmozyme": ("dornase alfa",),
    "verzenio": ("abemaciclib",),
    "glucophage": ("metformin",),
    "janumet": ("metformin", "sitagliptin"),
}

_FORM_WORDS = frozenset(
    "oral tablet capsule injection injectable solution suspension topical cream transdermal "
    "patch system inhalant inhalation inhaler mucosal spray prefilled syringe pen injector "
    "auto-injector drug implant intrauterine vaginal ring chewable extended delayed release "
    "metered dose dry powder er xr xl sr ir dr cr".split()
)
_SALTS = frozenset(
    "hydrochloride hydrocholoride sulfate sodium potassium citrate bitartrate succinate "
    "maleate hydrobromide bromide monohydrate besylate acetate tartrate mesylate porcine modified "
    "macrocrystals hcl hbr".split()
)
# "sodium chloride" or "ferrous sulfate" are the drug itself: never cut these down to the ion.
_IONS = frozenset("sodium potassium calcium magnesium ferrous ferric zinc".split())


def generic_ingredients(description: str) -> list[str]:
    """Sorted, lower-case ingredient names; empty if none can be derived."""
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", description.lower())
    text = re.sub(r"\bnda\d+\b|\babuse-deterrent\b", " ", text)
    text = re.sub(r"\bb[ -]?12\b", "b12", text)
    text = " ".join(text.split())
    # Leading pack size or duration: "0.25 ML", "24 HR", "24hr", "120 ACTUAT".
    text = re.sub(r"^(\d[\d.]*\s*(ml|hr|actuat)\b\s*)+", "", text)

    for brand, ingredients in BRANDS.items():
        if re.match(rf"{re.escape(brand)}(?![a-z])", text):
            return sorted(ingredients)
    if re.search(r"\bpack\b", text):
        return []  # an unknown branded pack hides its ingredients

    # "a 5 MG / b 10 MG" or "acetaminophen/hydrocodone" (but not the unit "mg/ml").
    names = set()
    for part in re.split(r"\s+/\s+|(?<=[a-z]{4})/(?=[a-z]{4})", text):
        name = re.split(r"(?:^|\s)\.?\d", part)[0]  # drop the strength and all after it
        words = [w for w in name.split() if w not in _FORM_WORDS]
        while (
            len(words) > 1 and words[-1] in _SALTS and not (len(words) == 2 and words[0] in _IONS)
        ):
            words.pop()
        if words:
            names.add(" ".join(words))
    return sorted(names)
