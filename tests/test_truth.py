"""Ground-truth harness: every case in tests/truth/cases.json is a part with ONE known change (or a
few, or none), and theseus must report exactly that: the right amount, in the right place,
nothing invented, nothing missed.

The checks here are wording-independent (numbers, locations, verdicts, counts), so they hold
whatever the report text says. What an engineer would expect to READ is kept per case in
cases.json as `plain_expected`, for wording tests to assert on.

Cases theseus gets genuinely wrong today are xfail(strict=True): they flip to a failure (and
need their mark removed) the moment they are fixed.

Regenerate the corpus:  python tests/truth/generate.py
Rewrite the baseline:   python tests/test_truth.py --baseline
"""

from __future__ import annotations

import functools
import json
import math
import os
import sys

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from theseus.agent import diff_payload  # noqa: E402
from theseus.analyze import analyze_pair  # noqa: E402
from theseus.diff import report_order  # noqa: E402

TRUTH_DIR = os.path.join(ROOT, "tests", "truth")
with open(os.path.join(TRUTH_DIR, "cases.json"), encoding="utf-8") as _fh:
    CASES = json.load(_fh)["cases"]
BY_ID = {c["id"]: c for c in CASES}

SUMMARY_KINDS = ("vertices", "retrim")  # side-effect summaries, not changes in their own right
UNCHANGED_VERDICTS = ("identical", "moved", "mirrored")

# Trust verdict on today's output, per case: (verdict, why). Verdicts:
#   CORRECT                 right feature, amount and place, readable as is
#   CORRECT-BUT-UNREADABLE  the numbers are right, but an engineer has to decode them
#   MISLEADING              true in a narrow sense, but a reader would come away believing something false
#   WRONG                   a change is missed, invented, or given the wrong size
TRUST = {
    "hole_wider": ("CORRECT", "hole recognised, Ø8 → 10 at (50, 25)"),
    "hole_wider_rev": ("CORRECT", "hole recognised, Ø10 → 8"),
    "blind_deeper": ("CORRECT-BUT-UNREADABLE", "depth +5 reported, but the hole floor is listed again as a separate 'plane z = 10 → 5' change"),
    "hole_moved": ("CORRECT", "hole axis moved 20 mm, (40, 25) → (60, 25)"),
    "hole_added": ("CORRECT", "added Ø8 through hole at (50, 25) (magnitude is a gap, 6.667, not a size)"),
    "hole_removed": ("CORRECT", "removed Ø8 through hole at (50, 25)"),
    "cbore_wider": ("CORRECT", "counterbore Ø10 → 12 recognised"),
    "slot_narrower_sym": ("CORRECT-BUT-UNREADABLE", "two plane findings +1.5 / -1.5 instead of 'slot 3 mm narrower'"),
    "slot_narrower_sym_rev": ("CORRECT-BUT-UNREADABLE", "two plane findings -1.5 / +1.5 instead of 'slot 3 mm wider'"),
    "slot_narrower_asym": ("CORRECT-BUT-UNREADABLE", "'plane y = 30 → 27' with no mention of a slot or its width"),
    "slot_wider": ("CORRECT-BUT-UNREADABLE", "two plane findings -2 / +2 instead of 'slot 4 mm wider'"),
    "pocket_deeper": ("CORRECT-BUT-UNREADABLE", "'plane z = 15 → 12', no mention of a pocket"),
    "boss_added": ("CORRECT-BUT-UNREADABLE", "two 'added face' lines (plane, cylinder Ø12), not 'added Ø12 boss, 8 tall'"),
    "boss_added_rev": ("CORRECT-BUT-UNREADABLE", "two 'removed face' lines, not 'removed Ø12 boss'"),
    "boss_taller": ("CORRECT-BUT-UNREADABLE", "'plane z = 28 → 32', no mention of the boss"),
    "block_longer": ("CORRECT-BUT-UNREADABLE", "'plane x = 200 → 230'; the re-trim summary quotes a 15 mm 'boundary shift'"),
    "block_longer_rev": ("CORRECT-BUT-UNREADABLE", "'plane x = 230 → 200'"),
    "block_thinner": ("CORRECT-BUT-UNREADABLE", "'plane z = 20 → 15'"),
    "fillet_bigger": ("CORRECT", "fillet R3 → 5 (location is mid-surface, 2.6 mm off the edge)"),
    "chamfer_bigger": ("CORRECT-BUT-UNREADABLE", "'plane ⟂ (0.7071, 0.7071, 0) offset -0.707' instead of 'chamfer 1 → 2 mm'"),
    "fillet_added": ("CORRECT", "added fillet R3 near the edge"),
    "part_translated": ("CORRECT", "moved +10 X, +5 Y, shape unchanged; the motion is the one finding (no face findings)"),
    "part_rotated": ("CORRECT-BUT-UNREADABLE", "data right: rotation 90° about Z through (0, 0, 0), no face findings; the headline reads 'moved rotated 90° about Z' and doesn't say about which point"),
    "reexport_identical": ("CORRECT", "identical (re-export)"),
    "reordered_identical": ("CORRECT", "identical despite different entity order"),
    "units_inch_vs_mm": ("CORRECT", "identical, with the inch conversion noted"),
    "hole_wider_and_longer": ("CORRECT-BUT-UNREADABLE", "both changes found; length is a plane line"),
    "tiny_longer": ("CORRECT-BUT-UNREADABLE", "+0.01 mm found (the limit now comes from the whole file's printed precision, not the changed value); reads 'plane x = 100 → 100.010'"),
    "small_longer": ("CORRECT-BUT-UNREADABLE", "+0.05 mm found; detection limit claimed is 0.01 mm for exact geometry"),
    "units_mislabeled": ("CORRECT-BUT-UNREADABLE", "a units_mismatch warning (25.4x, numbers look like inches) is raised, but the headline and findings still lead with the 25.4x face changes"),
    "mirrored": ("CORRECT", "mirror image about YZ, opposite hand; no face findings"),
    # Added after the trust test pass of 2026-12-09 (each was WRONG, MISLEADING or UNCLEAR there).
    "pocket_longer_deeper": ("CORRECT", "one line for the pocket: 6 mm longer in X and 3 mm deeper, located (was 'slot got wider' + a second 'pocket')"),
    "pocket_longer_deeper_rev": ("CORRECT", "the same, shorter and shallower"),
    "pocket_longer": ("CORRECT", "pocket at (50, 25) got 6 mm longer in X (was 'slot got 6 mm wider', no location)"),
    "cbore_deeper": ("CORRECT", "counterbore 5 → 7 deep, one change (its floor was also reported as a 'pocket')"),
    "csink_angle": ("CORRECT", "countersink angle 90° → 82° (was 'cone-shaped face moved 0.9 mm')"),
    "chamfer_added": ("CORRECT", "added 2 mm chamfer on the edge at (0, 0) (was 'added a sloped flat face')"),
    "through_to_blind": ("CORRECT", "no longer through: now 12 mm deep (depth was missing)"),
    "blind_to_through": ("CORRECT", "blind hole (12 mm deep) now goes through"),
    "shaft_longer": ("CORRECT", "part got 10 mm longer in Z, +Z end moved (was 'boss got taller')"),
    "shaft_longer_rev": ("CORRECT", "part got 10 mm shorter in Z"),
    "shaft_shorter_bottom": ("CORRECT", "part got 5 mm shorter; the -Z end moved 5 mm in +Z (was 'boss got shorter')"),
    "shaft_cross_hole": ("CORRECT", "added Ø6 through hole along X at (0, 0, 50) (was '(0, 50)', a point off the part)"),
    "noise_1nm": ("CORRECT", "identical: a 1 nm rigid offset is float noise (was 'moved 0 mm')"),
    "rot30_longer": ("WRONG", "needs theseus.diff.align to find the turn when the outline changed: 4 'tilted faces' + a hole move"),
}

# Today's genuine failures, per test. Each flips to XPASS (a failure, as strict) once fixed.
XFAIL_TRUTH: dict[str, str] = {}
XFAIL_PHANTOM: dict[str, str] = {}
XFAIL_UNITS: dict[str, str] = {}


def _param(ids, marks: dict) -> list:
    return [pytest.param(i, id=i, marks=pytest.mark.xfail(strict=True, reason=marks[i])) if i in marks else i
            for i in ids]


def _view(old: str, new: str, result: dict) -> dict:
    """The facts the checks need, straight from analyze_pair's result and the report section, so the
    harness stays wording- and schema-independent (diff_cad's compact payload can change shape)."""
    from theseus.compare import _grade, file_section, thresholds_for
    from theseus.fmt import fmt_len

    thresholds = thresholds_for("engineering")
    old_m, new_m, precise = result["old"], result["new"], result.get("precise")
    section = file_section(os.path.basename(new), old_m, new_m, thresholds, precise=precise,
                           warnings=result.get("warnings"))
    findings = []
    for f in report_order(precise["findings"]) if precise else []:
        mag = float(f["magnitude_mm"])
        kind = f.get("kind", "surface")
        grade = _grade(mag, 0.0, precise["floor_mm"], thresholds)
        findings.append({"what": f["what"], "where": None if f.get("at") is None else [float(v) for v in f["at"]],
                         "how_much_mm": mag, "how_much": fmt_len(mag), "kind": kind,
                         "severity": "info" if kind == "retrim" or grade is None else grade})
    vol_old, vol_new = old_m.get("volume_mm3"), new_m.get("volume_mm3")
    warnings = [w["message"] for w in result.get("warnings", [])]
    warnings += [*old_m.get("warnings", []), *new_m.get("warnings", [])]
    return {
        "verdict": section.status,
        "headline": section.headline,
        "largest_deviation_mm": float(section.largest_mm or 0.0),
        "detection_limit_mm": float(precise["floor_mm"]) if precise else 0.0,
        "motion": precise.get("motion") if precise else None,
        "alignment": precise.get("alignment") if precise else None,
        "metrics": {"delta": {"volume_mm3": None if vol_old is None or vol_new is None else vol_new - vol_old}},
        "findings": findings,
        "warnings": warnings,
        "warning_codes": [w["code"] for w in result.get("warnings", [])],
    }


@functools.lru_cache(maxsize=None)
def run(case_id: str) -> dict:
    """What theseus reports for a case (no images): the facts in _view, plus diff_cad's payload."""
    c = BY_ID[case_id]
    old, new = os.path.join(TRUTH_DIR, c["old"]), os.path.join(TRUTH_DIR, c["new"])
    result, _ = analyze_pair(old, new)
    view = _view(old, new, result)
    view["_payload"], view["_markdown"] = diff_payload(old, new, result)
    return view


def changes_of(p: dict) -> list[dict]:
    """Findings that are changes in their own right, not side-effect summaries."""
    return [f for f in p["findings"] if f["kind"] not in SUMMARY_KINDS]


def tol_mm(p: dict) -> float:
    return max(1e-3, 2 * p["detection_limit_mm"])


def near(where, change: dict) -> bool:
    if change["location"] is None:
        return True
    if where is None:
        return False
    d = np.asarray(where, float) - np.asarray(change["location"], float)
    if change.get("location_along"):
        d["XYZ".index(change["location_along"])] = 0.0
    return float(np.linalg.norm(d)) <= change["location_tol_mm"]


def size_matches(f: dict, change: dict, tol: float) -> bool:
    mag = f["how_much_mm"]
    if change["change"] in ("added", "removed"):
        # An added/removed feature's magnitude is how far its faces are from the other version:
        # anything up to the feature's own size is honest.
        return tol < mag <= max(change["amount_mm"], change["surface_shift_mm"]) + tol
    return abs(mag - change["amount_mm"]) <= tol or abs(mag - change["surface_shift_mm"]) <= tol


def matching_finding(p: dict, change: dict) -> dict | None:
    tol = tol_mm(p)
    for f in changes_of(p):
        if near(f["where"], change) and size_matches(f, change, tol):
            return f
    return None


def check_case(c: dict, p: dict) -> None:
    """Every wording-independent trust property for one case; raises AssertionError on the first breach."""
    tol = tol_mm(p)
    vol_delta = p["metrics"]["delta"]["volume_mm3"]
    if not c.get("expect_units_warning"):
        assert vol_delta is not None and abs(vol_delta - c["volume_delta_mm3"]) <= max(1e-3, 1e-6 * abs(c["volume_delta_mm3"])), \
            f"volume delta {vol_delta} vs truth {c['volume_delta_mm3']}"

    if c["expect_identical"]:
        assert p["verdict"] == "identical", f"verdict {p['verdict']!r}: {p['headline']}"
        assert not changes_of(p), f"identical part, but findings: {[f['what'] for f in changes_of(p)]}"
        assert p["largest_deviation_mm"] == 0.0
        return

    status = c.get("expect_status")
    if status == "moved":
        assert p["verdict"] == "moved", f"verdict {p['verdict']!r}: {p['headline']}"
        motion, want = p["motion"], c["expect_motion"]
        assert motion and not motion.get("mirror")
        assert abs(motion["rotation_deg"] - want["rotation_deg"]) <= 1e-6
        if want["rotation_deg"] == 0.0:
            assert np.allclose(motion["translation"], want["translation"], atol=tol)
        else:
            assert np.allclose(np.abs(motion["axis"]), np.abs(want["axis"]), atol=1e-6)
        return
    if status == "mirrored":
        assert p["verdict"] == "mirrored", f"verdict {p['verdict']!r}: {p['headline']}"
        mirror = (p["motion"] or {}).get("mirror") or (p["alignment"] or {}).get("mirror")
        assert mirror, "no mirror recorded"
        assert np.allclose(np.abs(mirror["normal"]), c["expect_mirror_normal"], atol=1e-6)
        assert abs(mirror["offset"]) <= tol
        return
    if c.get("expect_units_warning"):
        assert p["verdict"] != "identical", "files 25.4x apart in size called identical"
        return

    # A real change: it must be reported, at the right size and place, and nothing more.
    assert p["verdict"] == "changed", f"verdict {p['verdict']!r} for a real change: {p['headline']}"
    if c.get("expect_alignment"):
        want, got = c["expect_alignment"], p["alignment"]
        assert got and not got.get("mirror"), f"the part was turned as well as edited, but not lined up: {p['headline']}"
        assert abs(abs(got["rotation_deg"]) - want["rotation_deg"]) <= 1e-3
        assert np.allclose(np.abs(got["axis"]), want["axis"], atol=1e-6)
    for change in c["changes"]:
        found = matching_finding(p, change)
        assert found, (f"{change['feature']} {change['change']} {change['amount_mm']} mm at {change['location']} not reported; "
                       f"got {[(f['how_much_mm'], f['where'], f['what']) for f in changes_of(p)]}")
    biggest_truth = max(max(ch["amount_mm"], ch["surface_shift_mm"]) for ch in c["changes"])
    assert p["largest_deviation_mm"] <= biggest_truth + tol, \
        f"largest deviation {p['largest_deviation_mm']} mm exceeds the largest real change {biggest_truth} mm"
    # Inflation guard: today a slot or a blind hole can surface as two findings; more than that per
    # real change means theseus is inventing or splitting changes.
    assert len(changes_of(p)) <= 2 * len(c["changes"]), \
        f"{len(changes_of(p))} findings for {len(c['changes'])} real change(s): {[f['what'] for f in changes_of(p)]}"
    # The headline names the biggest real change, not a side effect.
    assert p["findings"] and p["findings"][0]["kind"] not in SUMMARY_KINDS


# --- tests ------------------------------------------------------------------------------------


def test_corpus_complete():
    for c in CASES:
        assert os.path.isfile(os.path.join(TRUTH_DIR, c["old"])), c["old"]
        assert os.path.isfile(os.path.join(TRUTH_DIR, c["new"])), c["new"]
        assert c["plain_expected"] and c["description_plain"]
        assert c["id"] in TRUST, f"no trust verdict recorded for {c['id']}"


@pytest.mark.parametrize("case_id", _param([c["id"] for c in CASES], XFAIL_TRUTH))
def test_truth(case_id):
    check_case(BY_ID[case_id], run(case_id))


@pytest.mark.parametrize("case_id", _param(
    [c["id"] for c in CASES if c["expect_identical"] or c.get("expect_status") in ("moved", "mirrored")], XFAIL_PHANTOM))
def test_no_phantom_findings(case_id):
    """When the shape didn't change, nothing in the payload may be graded as a change."""
    p = run(case_id)
    graded = [f["what"] for f in p["findings"] if f["severity"] == "changed"]
    assert not graded, f"{p['verdict']} part, yet {len(graded)} findings graded 'changed': {graded[:3]}"


@pytest.mark.parametrize("case_id", _param([c["id"] for c in CASES if c.get("expect_units_warning")], XFAIL_UNITS))
def test_units_warning(case_id):
    p = run(case_id)
    # A warning or the headline, not the per-file "Units:" info line that is always there.
    text = " ".join([*p["warnings"], p["headline"] or ""]).lower()
    assert "unit" in text, f"no different-units warning; headline: {p['headline']}, warnings: {p['warnings']}"
    assert "units_mismatch" in p["warning_codes"]


REVERSED = [c["id"] for c in CASES if c.get("reversed_of")]


@pytest.mark.parametrize("case_id", REVERSED)
def test_reversed_pairs_agree(case_id):
    """old→new and new→old are the same change: same verdict, same size, opposite volume."""
    fwd, rev = run(BY_ID[case_id]["reversed_of"]), run(case_id)
    assert fwd["verdict"] == rev["verdict"]
    assert math.isclose(fwd["largest_deviation_mm"], rev["largest_deviation_mm"], abs_tol=tol_mm(fwd))
    assert sorted(round(f["how_much_mm"], 3) for f in changes_of(fwd)) == \
        sorted(round(f["how_much_mm"], 3) for f in changes_of(rev))
    dv_f, dv_r = fwd["metrics"]["delta"]["volume_mm3"], rev["metrics"]["delta"]["volume_mm3"]
    assert math.isclose(dv_f, -dv_r, rel_tol=1e-6, abs_tol=1e-3)


# --- baseline ---------------------------------------------------------------------------------


def write_baseline(path: str = os.path.join(TRUTH_DIR, "BASELINE.txt")) -> None:
    import time

    counts: dict[str, int] = {}
    out = ["THESEUS TRUST BASELINE (tests/test_truth.py)",
           "Per case: harness result today, what theseus reports, the truth, and a trust verdict.",
           "Verdicts: CORRECT / CORRECT-BUT-UNREADABLE / MISLEADING / WRONG.",
           "Harness: PASS = all wording-independent checks pass; XFAIL = known-wrong, marked xfail(strict).", ""]
    started = time.time()
    for c in CASES:
        p = run(c["id"])
        results = []
        for name, check, marks in (
            ("truth", lambda: check_case(c, p), XFAIL_TRUTH),
            ("phantom", (lambda: test_no_phantom_findings(c["id"]))
             if c["expect_identical"] or c.get("expect_status") in ("moved", "mirrored") else None, XFAIL_PHANTOM),
            ("units", (lambda: test_units_warning(c["id"])) if c.get("expect_units_warning") else None, XFAIL_UNITS),
        ):
            if check is None:
                continue
            try:
                check()
                ok = "PASS"
            except AssertionError as e:
                ok = "FAIL: " + str(e).splitlines()[0][:160]
            if c["id"] in marks:
                ok = "XFAIL" if ok != "PASS" else "XPASS (remove the xfail mark)"
            results.append(f"{name} {ok}")
        verdict, why = TRUST[c["id"]]
        counts[verdict] = counts.get(verdict, 0) + 1
        out.append(f"[{verdict}] {c['id']}  ({'; '.join(results)})")
        out.append(f"  truth:   {c['plain_expected']}")
        out.append(f"  theseus: {p['verdict']}: {p['headline']}")
        for f in changes_of(p)[:3]:
            out.append(f"           - {f['how_much']}: {f['what']}")
        more = len(p["findings"]) - min(3, len(changes_of(p)))
        if more > 0:
            out.append(f"           (+{more} more: side effects/summaries)")
        out.append(f"  why:     {why}")
        out.append("")
    out.insert(5, "Summary: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) +
               f"  ({len(CASES)} cases, analysis {time.time() - started:.1f} s)")
    out.insert(6, "")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(out))
    print(f"wrote {path}")


if __name__ == "__main__" and "--baseline" in sys.argv:
    write_baseline()
