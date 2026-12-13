# How theseus works, and its limits

[Beta](#beta) · [Precision](#precision) · [Formats and units](#formats-and-units) ·
[Pull-request comments](#what-a-pull-request-comment-looks-like) · [How it works](#how-it-works) ·
[Limitations](#limitations)

## Beta

theseus 1.5 is a beta. What's solid: reading every listed format, the precise geometric diff
and its detection limits, the images, moved-part detection, the 3D viewer, and the local
commands, all covered by an automated test suite. What still needs real-world mileage:

- STEP and IGES exports from every CAD system — the test parts are generated, so files from
  SolidWorks, Fusion, Onshape, Creo, NX or Inventor may turn up cases we haven't seen;
- the GitHub comment on repositories other than this one, especially whether inline images show
  on private repositories (if they don't, use `images: artifact`);
- Windows and macOS: supported and tested in CI, but most hands-on use so far has been on Linux;
- very large assemblies (hundreds of MB);
- the MCP server with agents other than Claude Code and the Claude desktop app.

If a result is wrong or confusing, or a file won't load, please
[open an issue](https://github.com/arkapravopal04/theseus/issues/new/choose) with the report text
and `theseus --version`. **Don't attach confidential CAD files** — issues are public; a simple
part that shows the same problem is ideal.

## Precision

Every comparison states its **detection limit**: the smallest difference the two files can
actually represent. Above it, every difference is reported, with where it is. Below it,
differences are numerical noise, and a file reads as *identical (to within …)*. A sensitivity
threshold (10 µm / 0.1% by default) only decides whether a real difference is headlined as
*changed* or listed as a *micro-change* — it never hides one.

| Comparing | How | Detection limit |
|---|---|---|
| STEP/IGES/BREP ↔ STEP/IGES/BREP | every face matched by surface type and exact parameters (plane offset, cylinder axis and diameter, sphere, cone, torus); free-form faces by projection; every vertex by position | 0.1 nm (kernel precision), or coarser if the file declares or was written with less precision — the report says which |
| STL ↔ STL, same triangulation | per-vertex deltas | float32 storage: ~5 nm at 20 mm |
| mesh ↔ mesh, different triangulation | distance from each side's vertices to the other's surface, both ways | float precision on flat areas; on curves, each triangle's own chord error |
| STEP ↔ STL (or any B-rep ↔ mesh) | as above, measured exactly against the B-rep's true surfaces | as above |

Measured by the test suite (`tests/test_precision.py`), all detected and located (shown here in the
`--technical` wording):

| Change | Found as |
|---|---|
| one face of a 200 mm plate offset by 0.1 µm | `plane x = 200.00000 → 200.00010 — +0.1 µm` |
| a Ø8 hole enlarged by 2 µm | `through hole along Z Ø8.0000 → 8.0020 … — Ø +2.0 µm` |
| a hole moved 0.5 mm sideways (volume unchanged) | `… (50.000, 25.000) → (50.500, 25.000) — axis moved 0.500 mm` |
| the whole part rotated 0.01° | `plane y = 0.000 — tilted 0.01° (far edge moves 35.0 µm)` |
| one STL vertex moved 1 µm | `surfaces differ by up to 1.0 µm near (…)` |
| re-exported STEP, same geometry | `identical (to within 0.1 nm, exact B-rep)` |
| STEP vs its own coarse STL export | identical — the STL's chord error is recognised as tessellation, not a change |

## Formats and units

| Format | Extensions | Geometry | Units |
|---|---|---|---|
| STEP | `.step` `.stp` `.p21` | exact (B-rep) | from the file, converted to mm |
| IGES | `.iges` `.igs` | exact (B-rep) | from the file, converted to mm |
| OpenCascade BREP | `.brep` `.brp` | exact (B-rep) | none recorded — assumed mm, or `--units` |
| STL | `.stl` (ASCII or binary) | triangle mesh | none recorded — assumed mm, or `--units` |
| 3MF | `.3mf` | triangle mesh | from the file, converted to mm (none stated: assumed mm, or `--units`) |
| glTF binary | `.glb` | triangle mesh | metres (per the glTF spec), converted to mm |
| OBJ, PLY, OFF | `.obj` `.ply` `.off` | triangle mesh | none recorded — assumed mm, or `--units` |

Formats are recognised by content, not just extension: `PART.STEP`, a STEP file saved as
`part.step.bak`, and binary STLs whose header starts with "solid" all load correctly, and a
compiled `.obj` object file in the same repo is ignored rather than reported as a broken model.
Every report says where its units came from ("file units: inch, converted to mm" or "unitless
format, assumed mm"). When the two versions are exactly 25.4x or 1000x apart on every axis, theseus
says they look like different units, compares them rescaled, and leads with that instead of
listing every size as changed. `--units` then fixes a file with no unit (or a 3MF/GLB whose stated
unit the other file shows is wrong); for a STEP or IGES file, re-export it in the right unit.

## What a pull-request comment looks like

Every PR comment starts with a summary of what changed, then one expandable section per file:

| File | Result | What changed |
|---|---|---|
| `bracket.step` | **changed** | 1 change — hole moved 0.5 mm in +X: (50, 25) → (50.5, 25) |
| `cage.step` | **changed** | 1 change — slot got 3 mm narrower (46 → 43 mm) — volume +4.0% |
| `mount.step` | moved | part moved 5 mm in +X; shape unchanged |
| `arm-left.step` | **mirrored** | mirror image through z = 0 (opposite hand); shape otherwise identical |
| `plate.step` | tiny change | part got 0.001 mm longer in X (200 → 200.001 mm) (under 0.01 mm) |
| `housing.step` | identical | identical (re-export) |

When a file has several changes, the summary names the most important ones first (a hole before
the part's overall size) and counts the rest: `2 changes — through hole at (50, 25) got wider:
Ø8 → Ø10 mm; part got 30 mm longer in X (100 → 130 mm) — volume +30%`.

## How it works

1. `git diff --name-status -M` finds changed CAD files between the PR's merge base and head,
   following renames (a renamed part is diffed against its own history).
2. Each version is read as a raw blob (`git cat-file`), with Git LFS pointers resolved.
3. Both versions of a file are loaded and compared in a child process with a timeout — a
   malformed file that crashes or hangs the geometry kernel becomes one "Skipped" line, not a
   failed run. Exact formats are loaded with OpenCascade (`OCP`); meshes with `trimesh`.
4. The geometry is compared face by face (or surface to surface for meshes — see
   [Precision](#precision)), alongside volume, area, bounding box and centre of mass. A part
   whose volume, area and moments of inertia are unchanged is tested for a rigid move, then a
   mirror image: the old version, moved or reflected, must match the new one exactly before it's
   reported that way. If neither fits and the part still looks moved as well as edited, the
   versions are lined up first and the report says how. Holes and fillets are then
   recognised, so a resized hole reads as one line rather than several faces.
5. Images are rendered headless (VTK, on a private virtual display when there's no screen;
   a matplotlib fallback otherwise): added material in green, removed in red, or — for changes
   too small to see as material — a deviation map with a scale bar and a zoomed detail.
6. Everything is formatted as one markdown comment, edited in place on each push.

## Limitations

- **No native CAD formats.** No DWG, SLDPRT, IPT, F3D, CATPart or other proprietary format —
  there's no free reader for them. Export STEP alongside your native files.
- **Meshes are only as precise as their triangles.** A coarse STL cuts corners on curved surfaces;
  changes smaller than that chord error can't be seen in it (the report's detection limit says
  how small that is for each file). Flat areas keep full float precision.
- **Features are recognised from geometry, and only some of them.** There's no feature tree in an
  exchange file. Holes (through, blind, counterbored, countersunk, stepped) and fillets get named on
  exact B-reps; everything else, slots and pockets included, is reported face by face. Threads
  can't be seen: a tapped hole is a plain bore in a STEP file. Meshes have no features. A feature
  is only reported as changed if it's measurably off the other version.
- **Annotation geometry isn't compared.** When a file has solids, those are the part: sheets, wires
  and points (often PMI or construction geometry) only show as a count of open bodies. A real
  surface body in a file that also has solids is treated the same way.
- **Lining up is automatic and can decline.** A part moved or mirrored as well as edited is lined
  up first, and the report says how. It only happens on exact B-reps of up to 3,000 vertices, when
  at least 25% of vertices and 50% of analytic surface area then agree exactly and the part as it
  sits fits clearly worse. A heavily edited or re-modelled part may not qualify, and is then
  compared where it sits.
- **Open geometry has no volume.** A mesh with holes or a surface-only STEP/IGES has no inside, so
  its volume and centre of mass are reported as n/a (with a warning) rather than a made-up number;
  the bounding box, area and previews still work. Inside-out mesh bodies are flipped and noted.
- **"Volume", not "mass".** CAD exchange files carry no density, so nothing here is a mass or
  weight calculation.
- **Fork PRs** get a read-only token, so the comment can't be posted; the report is still in the
  run summary, and the images in the run's artifact.
- **Inline images on private repositories** are linked from the `theseus-assets` branch; whether
  GitHub displays them in comments for private repos hasn't been verified yet. If they don't
  show, use `images: artifact`.
