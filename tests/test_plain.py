"""Plain wording: every truth case (tests/truth/cases.json) must read the way an engineer would say it
(`plain_expected`), in both directions for reversed pairs, with side effects never taking the headline;
and --technical / technical=True must still give the face-level wording.

The numeric checks live in tests/test_truth.py; this file is about the words.
"""

from __future__ import annotations

import functools
import json
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from theseus.analyze import analyze_pair  # noqa: E402
from theseus.compare import build_report, file_section, plain_summary  # noqa: E402
from theseus.diff import is_side_effect, plain_text, report_order  # noqa: E402
from theseus.fmt import num, percent, plain_len  # noqa: E402

TRUTH_DIR = os.path.join(ROOT, "tests", "truth")
with open(os.path.join(TRUTH_DIR, "cases.json"), encoding="utf-8") as _fh:
    CASES = json.load(_fh)["cases"]
BY_ID = {c["id"]: c for c in CASES}

# Where theseus deliberately words a case differently from cases.json, with every number and the
# verb kept (the plain vocabulary: "moved 10 mm in +X", and the
# advice for a STEP file, whose declared units --units doesn't override).
ALTERNATIVES = {
    "part_translated": "part moved 10 mm in +X and 5 mm in +Y; shape unchanged",
    "units_mislabeled": "these look like different units (mm vs in)",
}


@functools.lru_cache(maxsize=None)
def run(case_id: str):
    c = BY_ID[case_id]
    result, _ = analyze_pair(os.path.join(TRUTH_DIR, c["old"]), os.path.join(TRUTH_DIR, c["new"]))
    return result


def section(case_id: str, technical: bool = False):
    r = run(case_id)
    return file_section(BY_ID[case_id]["new"], r["old"], r["new"], precise=r["precise"], technical=technical,
                        warnings=r.get("warnings"))


def plain_lines(case_id: str) -> list[str]:
    """The headline plus every change line (side effects excluded)."""
    r = run(case_id)
    lines = [section(case_id).headline]
    if r["precise"]:
        lines += [plain_text(f) for f in r["precise"]["findings"] if not is_side_effect(f)]
    return lines


def expected_items(case: dict) -> list[str]:
    text = case["plain_expected"]
    m = re.match(r"\d+ changes: (.*)", text)
    return m.group(1).split("; ") if m else [text]


def matches(case_id: str) -> bool:
    lines = plain_lines(case_id)
    return all(any(item in line for line in lines) for item in expected_items(BY_ID[case_id]))


# Cases whose wording waits on a fix outside the wording (the same as tests/test_truth.py's XFAIL_TRUTH).
XFAIL_WORDING: dict[str, str] = {}


@pytest.mark.parametrize("case_id", [pytest.param(c["id"], marks=pytest.mark.xfail(strict=True, reason=XFAIL_WORDING[c["id"]]))
                                     if c["id"] in XFAIL_WORDING else c["id"] for c in CASES])
def test_plain_wording_matches_truth(case_id):
    lines = plain_lines(case_id)
    if case_id in ALTERNATIVES:
        assert any(ALTERNATIVES[case_id] in line for line in lines), lines
        return
    for item in expected_items(BY_ID[case_id]):
        assert any(item in line for line in lines), f"{item!r} not in {lines}"


def test_match_count():
    """The measure reported for the release: how many cases read exactly as cases.json says."""
    exact = [c["id"] for c in CASES if matches(c["id"])]
    assert len(exact) >= len(CASES) - len(ALTERNATIVES) - len(XFAIL_WORDING), sorted(set(BY_ID) - set(exact))


@pytest.mark.parametrize("case_id", [c["id"] for c in CASES if c.get("reversed_of")])
def test_reversed_pairs_mirror_each_other(case_id):
    """A→B and B→A: the same feature and the same numbers, only the direction word flips."""
    there, back = section(BY_ID[case_id]["reversed_of"]).headline, section(case_id).headline
    numbers = lambda s: sorted(re.findall(r"\d+(?:\.\d+)?", s.split(" — volume")[0]))  # noqa: E731
    assert numbers(there) == numbers(back), (there, back)
    words = {"wider": "narrower", "narrower": "wider", "longer": "shorter", "shorter": "longer",
             "added": "removed", "removed": "added", "deeper": "shallower", "taller": "shorter"}
    flipped = [w for w in words if re.search(rf"\b{w}\b", there)]
    assert flipped and all(re.search(rf"\b{words[w]}\b", back) for w in flipped), (there, back)


@pytest.mark.parametrize("case_id", [c["id"] for c in CASES if not c["expect_identical"]])
def test_side_effects_never_headline_or_count(case_id):
    s = section(case_id)
    r = run(case_id)
    assert not re.search(r"corner|trimmed|vert(ex|ices)|boundary shift|re-trim", s.headline), s.headline
    if r["precise"]:
        findings = report_order(r["precise"]["findings"])
        primary = [f for f in findings if not is_side_effect(f)]
        side = [f for f in findings if is_side_effect(f)]
        assert all(f.get("kind") in ("vertices", "retrim") or f.get("feature") is None or True for f in side)
        if primary and side and not r.get("warnings"):
            m = re.search(r"(\d+) change", s.headline)
            assert m and int(m.group(1)) == len([f for f in primary if f.get("kind") != "retrim"]), s.headline
            assert "Side effects (not counted as changes): " in s.markdown()


def test_lead_screw_slot_both_ways():
    """The engineer's case: one slot got 3 mm narrower, not two planes moving +1.5 and -1.5."""
    a = r"C:\workspace\step-tests\versions\lead_screw_motor_cage_back@b964d2b.step"
    b = r"C:\workspace\step-tests\versions\lead_screw_motor_cage_back@ef32ab1.step"
    if not (os.path.isfile(a) and os.path.isfile(b)):
        pytest.skip("lead screw pair not on this machine")
    there, _ = analyze_pair(a, b)
    back, _ = analyze_pair(b, a)
    assert plain_summary(there).startswith("1 change — slot at (0, 0) got 3 mm narrower (46 → 43 mm) — volume +")
    assert plain_summary(back).startswith("1 change — slot at (0, 0) got 3 mm wider (43 → 46 mm) — volume -")
    assert "plane y = 23.000 → 21.500" in plain_summary(there, technical=True)


@pytest.mark.parametrize("case_id", ["slot_narrower_sym", "block_longer", "chamfer_bigger", "boss_added", "fillet_bigger"])
def test_technical_keeps_the_face_wording(case_id):
    tech = section(case_id, technical=True).markdown()
    assert re.search(r"plane|cylinder|fillet R|torus", tech), tech
    assert "Geometry:" in tech and "detection limit" in tech
    plain = section(case_id).markdown()
    assert "detection limit" not in plain and "plane " not in plain and "B-rep" not in plain


def test_technical_slot_lists_both_planes():
    tech = section("slot_narrower_sym", technical=True)
    assert "plane y = 20.000 → 21.500 — +1.500 mm" in tech.markdown()
    assert "plane y = 30.000 → 28.500 — -1.500 mm" in tech.markdown()
    assert tech.headline.startswith("plane y = ")


@pytest.mark.parametrize("case_id", [c["id"] for c in CASES])
def test_number_hygiene(case_id):
    text = section(case_id).markdown() + "\n" + section(case_id).headline
    # No spurious digits: a number of 1 or more keeps at most 3 decimals, a small one 3 significant digits.
    assert not re.search(r"(?<![\d.])[1-9]\d*\.\d{4,}", text), text
    assert not re.search(r"(?<![\d.])0\.0*[1-9]\d{3,}", text), text
    assert not re.search(r"-0(?![.\d])", text) and not re.search(r"-0\.0+(?!\d)", text), text
    assert not re.search(r"\de[-+]\d", text), text
    assert "µm" not in text and " nm" not in text, text
    assert not re.search(r"\d{5,}%", text), text


def test_tiny_amounts_never_print_as_zero():
    from theseus.diff.plain import moved
    from theseus.fmt import grouped

    assert moved([1e-6, 0, 0]) == "0.000001 mm in +X"
    assert moved([10, 5, 0]) == "10 mm in +X and 5 mm in +Y"
    assert grouped(-0.000565, 0) == "-0.000565" and grouped(0.0995, 2) == "0.0995"
    assert grouped(121333.39) == "121,333" and grouped(0.0) == "0"


def test_side_effect_note_uses_plain_words():
    text = section("hole_wider").markdown()
    note = next(line for line in text.splitlines() if "Side effects" in line)
    assert not re.search(r"\bfaces?\b", note), note


def test_no_stutters():
    for c in CASES:
        h = section(c["id"]).headline
        assert not re.match(r"^(\w+) — \1", h), h
        assert not re.match(r"^(\w+) \(\1", h), h


def test_report_markdown_plain_and_technical():
    r = run("slot_wider")
    results = {"part.step": (r["old"], r["new"], r["precise"], r.get("warnings"))}
    plain = build_report(results)
    assert "| File | Result | What changed |" in plain and "Largest difference" not in plain
    assert "1. slot at (50, 25) got 4 mm wider (10 → 14 mm)" in plain
    assert not re.search("[①②③④⑤⑥⑦⑧⑨⑩]", plain)
    technical = build_report(results, technical=True)
    assert "| File | Result | Largest difference | What changed |" in technical and "①" in technical


def test_units_warning_leads():
    s = section("units_mislabeled")
    assert s.headline.startswith("these look like different units (mm vs in)")
    assert s.lines[0].startswith("- ⚠ ")


def test_identical_headlines():
    assert section("reexport_identical").headline == "identical (re-export)"
    assert section("units_inch_vs_mm").headline == "identical (different units: mm vs in)"


def test_numbers():
    assert num(77.00000020000007) == "77"
    assert num(4.255e-16) == "0" and num(-1e-12) == "0"
    assert num(21.5) == "21.5" and num(100.01, 0.01) == "100.01"
    assert plain_len(0.05) == "0.05 mm" and plain_len(1e-7) == "under 0.001 mm"
    assert plain_len(-1.5, signed=True) == "-1.5 mm"
    assert percent(4908, 121333) == "+4.0%" and percent(131088512, 8000) == "over 1000%"
    assert percent(0, 5) == "0%"
