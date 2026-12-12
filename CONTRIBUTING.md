# Contributing

## What this repo is

Recovered Ford Racing 2 car assets, plus the tools that recovered them and the verifiers that
check the result. Two corpora:

- `games/ford-racing-2/` — the verbatim extraction from the PAL PS2 disc (serial SLES-51705), one folder
  per car, provenance and sha256 per file. Joined on the `CARDATA.DAT` `:CAR_TYPE` code.
- `games/ford-racing-2/recovered/` — the canonical outputs, each car carrying a hash-verified `manifest.json`.

`research/evidence/` holds the receipts that back the claims in `research/*.md`.

## Prerequisites

- **Repo-owned parsers.** The recovery parsers are in `tools/`. Their corpus regression runs on the
  committed reference models. Full archive and VU checks need private static inputs; provision them
  with `tools/provision_static_inputs.py` (see [the input guide](docs/static-inputs.md)).
- **Python 3.12 or newer** as `python3` for the default showcase checks. CI runs 3.12; `tools/check.sh`
  refuses an older interpreter (macOS's `/usr/bin/python3` is 3.9 — put a newer one first on `PATH`).
  `tools/check.sh` also runs `ruff` when it is installed (`pip install ruff`; CI installs it). Tools
  that read zstd-compressed captures (`trace_car_packets.py`, `gsdump.py`,
  `independent_packet_color_check.py`) need the `zstd` command; `probe_mark_exhaustive.py` and
  `independent_packet_color_check.py` also need numpy, and `probe_mark_exhaustive.py` Python 3.14.
- **Forza Motorsport 4** game checks also use NumPy, Pillow and `cabextract`.
  See [the tested versions and setup](research/forza-4.md) before running
  `tools/check.sh --game forza-4`, `--games` or `--full`.
- **Node.js 22** — explicitly provisioned in CI for the viewer regressions. Missing Node is a CI failure;
  local runs record a skip when it is unavailable.
- **Blender 4.5.14** — for the dealership import/edit/export regression and `tools/validate_blender_import.py`. The pinned vendor dmg sits in
  `tools/validation-runtime/` (gitignored; re-download and check it against the pinned sha256).
- **PINE + PCSX2** — only for live capture, under `tools/headless-runtime/` (container).

A check whose runtime is missing is a `fail` when `CI` is set and a `skip` otherwise
(`tools/run_checks.py`, `_run_check`). If your shell exports `CI=true` — some agent harnesses and
local CI shims do — a local run reports missing Node or Blender as **failures**, not skips. Read
`results.json` before treating the roundtrip rows as a regression, and prefer
`env -u CI tools/check.sh …` for a local run. The check is absent-runtime, not a defect in the
changed code.

## Static inputs

Some verifiers read inputs derived from the game executable. They are never committed; the
receipts carry their SHA-256 pins, and a tool refuses an input that differs from its pin. Three
environment variables or the explicitly provisioned `.scratch/input-paths.json` name them. Environment
variables override that config. See [input provisioning and regeneration](docs/static-inputs.md).

| Variable | What it points at | Pinned by |
| --- | --- | --- |
| `CARMODELS_OVERLAY_DIR` | A directory with `overlay-N.bin` (raw VU1 microcode) and `overlay-N.s` (its disassembly) for N = 0–6 | `research/evidence/packet-continuation/vu-overlay-residency.json` |
| `CARMODELS_TYPED_EXPORT` | A directory with `inventory.json` and `decompilation/functions/<entry>.c` (the typed decompilation export) | `research/evidence/continuation/source-refresh/refresh-identity.json` |
| `CARMODELS_EXECUTABLE` | The PAL executable `SLES_517.05` | the same file |

```sh
export CARMODELS_OVERLAY_DIR=… CARMODELS_TYPED_EXPORT=… CARMODELS_EXECUTABLE=…
python3 tools/static_inputs.py      # one line per input: found, and equal to its pin
```

The static-input lookup stops with one line naming a missing variable. Legacy recovery tools also
need the archive data in the local bundle. Checks that
need all three skip by name in `tools/check.sh` when they are absent. Captured inputs (savestates,
GS dumps, unpacked memory under `research/evidence/continuation/runtime/`) are gitignored too and
pinned by receipt; re-capture them live (see `tools/headless-runtime/`).

## Run from the repo root

```sh
cd projects/carmodels
python3 tools/verify_recovered_asset_index.py
```

Scripts resolve paths from their own location (`Path(__file__).resolve().parents[1]`), and import the repo-owned parsers. Run them from the repo root.

## The check to run before a PR

Run `tools/check.sh`. By default it runs the car-model showcase checks: `ruff`, the viewer and dealership
tests, model integrity (asset index, bakes, materials, source catalogs), dealership freshness and the
Blender edit roundtrips. CI runs the same default.

The game checks — per-game extractors, decoders and importers, disc and executable re-derivations, and the
recovery research verifiers — are opt-in. The car models they produced are committed, so they matter only
when you change extraction, conversion or recovery tooling. `tools/check.sh --games` adds game-tool
tests without bulk corpus, disc or private-input re-derivation. `tools/check.sh --game <slug>` adds only
that game's tests; repeat `--game` to select several games. Both include the normal showcase checks.
Use `tools/check.sh --full` for every check, or `--game <slug> --full` for the showcase and one game's
complete coverage. `--only name1,name2` runs explicitly named checks of either kind, including expensive
checks, and cannot be combined with tier flags. A default run records the game checks it left out
under `not_run` in `results.json`. A new check joins the default only when it is listed in `SHOWCASE` in
`tools/run_checks.py`. Game-tool checks are selected by the `GAMES` prefixes. Whole-corpus and
private-input checks belong in `FULL_ONLY`, preserving explicit `--full` and `--only` execution.

`tools/check.sh --list` lists every stable check name. Combine it with tier flags to preview a selection
without running it, for example `tools/check.sh --game gran-turismo-4 --full --list`.
Checks audited as independent run concurrently, up to four at a time (fewer on machines with
fewer CPUs). `--jobs N` sets the limit; `--jobs 1` preserves serial execution in registry order.
Shared receipt writers, whole-corpus checks, Blender and checks that exercise existing process
pools run alone, after all earlier checks finish and before any later checks start. These
safeguards apply within one invocation; run separate invocations sequentially in the same checkout.
New checks run alone by default. Add an exact name to `PARALLEL_SAFE` in `tools/run_checks.py`
only after auditing its transitive calls for shared writes and process pools. Revisit that
classification when changing a check's fixtures or callees: GT4 catalog tests currently stay
below the pool threshold, and MCLA catalog tests use one worker.

Every run retains complete per-command logs, exit codes, durations and pass/fail/skip states
in `results.json`; the printed evidence directory defaults to a unique `.scratch/checks/run-*`.
Pass `--evidence-dir <empty-directory>` to choose the location. Existing logs are preserved.
A later successful command cannot mask an earlier failure. CI uploads this evidence even
when checks fail. Optional private-input skips remain visible and do not count as passes.
Completion messages appear as checks finish; manifest rows retain registry order. The coordinator
atomically replaces the manifest after each completion. `jobs` and total `elapsed_seconds`
record the run configuration and wall time; each row includes `parallel` and `started_seconds`
relative to run start. `created_utc`, `git_sha`, `branch` and `runner` (python version, node
presence and exact version, platform) stamp every manifest so a stale evidence dir maps to its commit.
`run_id`, `working_tree_sha256`, `dirty`, catalog hashes and the optional
`CARMODELS_INCIDENT_ID` also identify the tested working state. The history ledger
records the absolute evidence directory to avoid ambiguous basenames.
`run-index.json` beside it carries the same stamp with pass/fail/skip totals for listing CI runs.
Every CLI run also appends one JSONL line to `.scratch/check-history.jsonl` (local only) with
per-check statuses and durations for timing trends and flake counts. `pending` lists selected
checks still running or waiting, so an interrupted run remains distinguishable from a completed
run. `not_run` lists checks excluded by selection.
The review bundle builder refuses manifests with pending checks; older completed manifests remain usable.

Both viewers retain bounded incident history and expose export/state replay controls.
The local server mirrors reports for agent access and writes rotating structured service logs.
See [incident diagnostics](docs/diagnostics.md) for collection, privacy, retrieval and replay.

Optional profiling advice is available with
`python3 tools/check_advice.py diagnostics.json --live --output new-receipt.json`. It uses the existing
optional TypeSafe SDK and server-side `OPENROUTER_API_KEY`. Diagnostics contain only a `question`
(up to 500 characters) and `observations` (1–12 strings, each up to 1200 characters). Supply measured
public diagnostics, never credentials or private asset contents. This explicit command sends them to
OpenRouter; normal checks and its offline tests never call the model. Choice selects a fixed profiling
direction or no-match, independent Nouls check each direction's fit, and Score rates measurement
specificity. Code retains distributions and withholds weak or invalid suggestions. Advice never
executes, changes, skips or approves checks. The output must be a new file. See
[the performance investigation](research/check-performance.md) for experiments and accuracy limits.

The `dealership_roundtrip` check uses `CARMODELS_BLENDER`, `blender` on PATH, or the locally
mounted pinned runtime at `.scratch/blender-4.5.14/Blender.app/Contents/MacOS/Blender`.
CI downloads and hash-checks the pinned Linux Blender release. The check operates entirely
on temporary model copies; production dealership/source GLBs are verified unchanged.

In the table, the rows through the viewer tests are in the default run and the game-tool tests run with
`--games`, except `test_mcla_preview_ui.mjs` in the MCLA row, which runs by default. Whole-corpus,
disc, coverage and private/captured-input checks require `--full` or an explicit `--only`. Of the
commands listed after the table, `--full` runs those `--list` names;
`test_car_mips.py`, `verify_selector_word.py` and `validate_blender_import.py` are standalone and run
only directly.

| Command | What it covers | Inputs |
| --- | --- | --- |
| `node tools/test_mc3_gs_raster.mjs`, `python3 tools/test_mc3_environment_raster.py`, `python3 tools/test_mc3_reference_runtime.py`, `python3 tools/test_verify_mc3_raster_reference.py` | Native GIF/VIF bounds, exact FMA and selected software-GS precision, source binding, deterministic execution adapters and independently measured capture goldens | Committed fixtures; Node.js + Python |
| `python3 tools/verify_mc3_raster_reference.py` (`mc3_raster_reference_native`, full MC3 tier) | Reexecutes original EE/VU helpers and all selected source batches; independent GS hidden-geometry controls and byte-exact 256/64 RGBA comparisons across three replays | Original MC3 disc, Node.js, optional pinned AVX2/FMA Docker reference; explicit skip if unavailable |
| `python3 tools/verify_recovered_asset_index.py` | Derives the expected index from producer receipts, re-hashes 2579 artifacts across 35 cars, and requires corrupt manifests, cross-car record swaps and changed declarations each to be rejected | Committed corpus |
| `python3 tools/test_model_catalog.py` | Multi-game IDs, encoded paths, duplicate IDs, traversal and corrupt export controls | Python + committed indexes |
| `python3 tools/test_export_materials.py` | Source texture/selector ownership across 35 GLBs, with an in-range wrong-material mutation | Committed corpus |
| `python3 tools/build_dealership.py --check` | Read-only equality of compiled dealership data against current editable GLBs/catalog; stale geometry, metadata and missing output fail | Committed dealership inputs |
| `python3 tools/build_game_paints.py --check`, `python3 tools/test_build_game_paints.py`, `node tools/test_game_paint.mjs` | Current source/working GLB palette pins; same-game and native-identity boundaries; independent paint bindings, persistence and selected-colour GLB export preserving binary data and native variants | Committed GLBs and palettes; Python + Node |
| `tools/check.sh --only dealership_roundtrip` | Real Gran Torino import, 20% geometry edit, export, rebuild and source preservation | Pinned Blender 4.5.14 |
| `python3 tools/test_model_png.py`, `python3 tools/test_run_checks.py`, `python3 tools/test_review_payload.py` | PNG filters/RGB conversion and corrupt textures; failure aggregation/logs/runtime controls; raw review scope, budgets and escalation controls | Python |
| `node tools/test_dealership.mjs`, `python3 tools/test_build_dealership.py`, `python3 tools/test_build_showcase.py`, `python3 tools/test_bake_models.py` | Independent editable dealership GLBs/catalog and rebuild preservation; 35 source-bake triangle/normal/transform/hub checks; bounded GPU resources, malformed meshes and load timeouts; source icon/GLB pins with corruption controls | Node.js + Python + committed reference corpus; no npm install |
| `node tools/test_viewer_materials.mjs`, `node tools/test_model_load.mjs`, `node tools/test_viewer_loading.mjs` | Linear material factors, separate index namespaces, malformed containers, stalled reads, actual viewer load callback and recovery | Node.js + committed corpus; no npm install |
| `tools/test_gt4_*.py`, `test_extract_gt4_cars.py`, `test_import_gt4_catalog.py`, `test_import_gt4_dealership.py` | RoFS, VIF, Tex1, SpecDB, GLB and import tamper controls with pinned real-data values | Python + committed GT4 fixture car, spec database and previews |
| `tools/test_gt_*.py`, `test_import_gt_dealership.py` | GT1 archive, wheel/body/CTEX, repaired normal/winding and canonical migration controls; all 728 native pairs and 342 public families | Python + local GT1 extraction and committed canonical exports |
| `python3 tools/export_gt_models.py --check` (`gt_models`) | Re-derives all canonical GT1 exports, aliases and file inventory; selected with `--game gran-turismo --full` | Local GT1 extraction |
| `python3 tools/test_gt_metadata.py`, `python3 tools/test_gt_native_data.py` | Exact SPEC/colour joins, unresolved identities, native source/face/shadow/LOD/wheel preservation, all material variants and corrupt-input controls | Committed native GT1 metadata and compact lookup receipts |
| `python3 tools/extract_gt_cars.py --check` (`gt_extraction`) | Re-derives all retained GT1 native assets from the local disc; skips when the disc is absent | Local GT1 CD image |
| `python3 tools/import_gt4_catalog.py --check` (`gt4_catalog`) | Re-derives all 730 GT4 previews and native ZIPs from the local extraction; skipped when only the committed fixture is present, failed when the extraction is partial | Local GT4 extraction and native ZIPs |
| `python3 tools/extract_gt4_cars.py --check` (`gt4_extraction`) | Re-derives all 6,591 GT4 extraction files from the disc; skipped when the ISO is absent | Local GT4 ISO |
| `tools/test_aes_decrypt.py`, `test_xdvdfs.py`, `test_xex2.py`, `test_mcla_rpf.py`, `test_extract_mcla_cars.py` | AES vectors; XDVDFS, XEX2, encrypted RPF3 and MCLA extraction tamper controls on synthetic discs | Python |
| `python3 tools/line_coverage.py --minimum 95 …` (`line_coverage`), `python3 tools/test_line_coverage.py` | Stdlib-`trace` line coverage of the MCLA readers, decoders and verifiers and the review bundle builder under their tests; fails below 95% | Python |
| `python3 tools/extract_mcla_cars.py --check` (`mcla_extraction`) | Re-derives all 10,702 MCLA extraction files from the disc; skipped when the ISO is absent | Local MCLA ISO |
| `tools/test_mcla_lzx.py`, `test_mcla_resource.py`, `test_mcla_model.py`, `test_mcla_texture.py`, `test_mcla_tuning.py`, `test_verify_mcla_resources.py`, `test_verify_mcla_decoding.py` | LZX streams from a test-only encoder; synthetic models, tiled textures and tuning with one mutation per structural rule; both verifiers on a synthetic disc and extraction | Python |
| `python3 tools/verify_mcla_resources.py` (`mcla_resources`) | Decompresses all 15,480 RSC5 resources of the disc to their declared sizes and reproduces the output digests; 7 tamper controls (about 3.5 min on 10 processes) | Local MCLA ISO |
| `python3 tools/verify_mcla_decoding.py` (`mcla_decoding`) | Decodes every car model, texture (to RGBA), tuning file and streaming map of the local extraction, checks the shader and tuning joins; 13 controls (about 2 min) | Local MCLA extraction |
| `tools/test_mcla_names.py`, `test_mcla_preview.py`, `test_mcla_preview_geometry.py`, `test_import_mcla_catalog.py`, `test_import_mcla_dealership.py`, `test_mcla_preview_experiments.py`, `node tools/test_mcla_preview_ui.mjs` | UI-key names and fallback controls; stock-slot assembly, shared-wheel guards; source-pinned preview geometry cleanup and tamper controls; native ZIP and editable preservation; changing semantic state; all106 real editable preview loads | Python + Node + committed previews |
| `python3 tools/mcla_names.py` (`mcla_names`), `python3 tools/import_mcla_catalog.py --check` (`mcla_catalog`) | Reproduce the106 display-name receipt and rederive all106 previews/native ZIPs; skip when the local disc/extraction is absent | Local MCLA disc/extraction |
| `python3 tools/verify_config_data_sound.py` | 35 cars × config (11 files) + data DAT + sound chain | Private archive/executable bundle |
| `python3 tools/verify_sound_bank_index.py` | Sound bank reconciliation | Private archive/executable bundle |

Slower but still offline:

- `python3 tools/test_car_mips.py` (~12 s)
- `python3 tools/verify_selector_word.py` (~16 s)
- `python3 tools/verify_vu_dispatch_map.py` (<1 s; static VU1 dispatch map, 14 mutation controls) and `python3 tools/test_vu_dispatch_map.py` (~1 s) — both need the static inputs
- `python3 tools/verify_vu_pass_handlers.py`, `python3 tools/test_vu1_decode.py` and
  `python3 tools/test_vu_pass_handlers.py` — decoded static pass-4/5 handlers, numeric cross-checks
  and mutation controls; need the configured overlays.

Captured-input checks (no live emulator run):

- `python3 tools/verify_vu_handler_dump.py` and `python3 tools/test_vu_handler_dump.py` compare
  100 pass-4/5 draws; need the pinned race94 GSDump and race95 retained EE/VU captures.

- `python3 tools/verify_pass_source_join.py` and `python3 tools/test_pass_source_join.py` join
  all 37 aligned pass-4 and 63 pass-5 draws to source Headers and the pass-4 view render target,
  reproduce its committed capture-time GS PNG, and reject wrong-Header/wrong-texture controls.
  They need the same runtime captures, `race95-GS.bin`, and the configured executable/typed export.
  Use `--write` only to establish/review an intentional new receipt and PNG; normal runs verify both.

Additional runtime checks:

- `tools/validate_blender_import.py` — run through Blender:
  `blender --background --python tools/validate_blender_import.py`
- Anything under `tools/headless-runtime/` — needs the PINE/PCSX2 container and the disc.

## Read a pass correctly

Each verifier is **self-checking**: it mutates copies of the corpus (rehashed manifests, swapped
records, altered declarations) and requires every mutation to be rejected. A pass therefore means
*the corpus is unaltered **and** the tamper controls still fire* — not merely "no exception was
raised". Success prints `VERIFY OK` / `PASS` and exits 0; anything else exits non-zero.

Do not read a green run as covering what the verifier's own `scope` field excludes. Several of them
record `render_fidelity_complete: false` deliberately — geometry, textures, liveries and GLB output
are covered by other verifiers, and full game-render equivalence is still open.

## Receipts

GT1 metadata upgrades use `python3 tools/extract_gt_cars.py --refresh-metadata`,
then `python3 tools/export_gt_models.py`, `python3 tools/build_model_catalog.py`,
`python3 tools/import_gt_dealership.py --upgrade-unedited` and
`python3 tools/build_dealership.py`. The extraction refresh rederives every native
asset before replacing derived manifests; changed native bytes or unexpected files
abort the refresh. It retains `SYSTEM.DAT` alongside CARINF. The disc can be supplied
under `games/source-data/PS1/gran-turismo/` or the historical `game-files/` path.
Run `tools/check.sh --game gran-turismo --full` after this derivation changes.

Verifiers write their JSON receipt under `research/evidence/<area>/`. Those receipts are committed:
re-running a verifier should reproduce its receipt and leave the tree otherwise unchanged. A run that
modifies a committed receipt is a finding, not a cleanup.

`.gitignore` tracks an evidence area only when a verifier writes it or a check reads it; a new verifier
adds its own `!research/evidence/<area>/` line. One-off session output (teardowns, Jev batteries, review
screenshots and logs) belongs in `.scratch/research/<session>/`, never in a new dated area. Run logs, raw
continuation dumps and capture screenshots stay local even inside tracked areas; their receipts pin them
by sha256.

The `battery_*` scripts are historical model-judgment experiments, not routine check entry points.
Recovery tools use the local input bundle and repo-owned parsers. Historical receipts preserve their
original provenance text; it is a record of an earlier run, not a current dependency.

## Branches and merging

`main` is protected: no direct pushes, no force pushes, no deletion, and the rules apply to admins
too. Every change reaches `main` through a pull request from a feature branch.

- Branch off `main` using Conventional Branch names: `feature/…`, `bugfix/…`, `chore/…`, lowercase,
  hyphenated. Commit headers use `<type>: <description>`.
- Open the PR against `main` with the template filled in. Resolve every review conversation
  before merging. CI runs `tools/check.sh`; when Actions is unavailable, an explicitly authorized
  merge uses the recorded full local run, with the unavailable CI status stated in the PR.
- **Cleanup after merge is part of merging.** GitHub deletes the remote branch automatically when a
  PR merges. Locally, run `tools/git_cleanup.sh` (`--dry-run` to preview). It fast-forwards
  `main`, then deletes each local and remote branch whose merged PR's head commit equals the
  branch tip, and removes its worktree if the worktree is clean. Branches with unmerged work,
  or with commits added after the merge, are left alone.

## Issues and PRs

- File issues through the forms in `.github/ISSUE_TEMPLATE/`. Real evidence, ordered reproducible
  steps, and unchecked acceptance criteria that a developer could verify without the originating chat.
- PRs follow `.github/PULL_REQUEST_TEMPLATE.md`. The Evidence section wants the command you actually
  ran and its observed result, **Before** and **After**; name what you could not verify instead of
  leaving it implied, and keep failed checks visible.
- Triage labels are the five canonical roles — see `docs/agents/triage-labels.md`.
- Agent-facing repo config (issue tracker, labels, domain docs) is in `AGENTS.md` and `docs/agents/`.
- Code review standards are in `CODING_STANDARDS.md`; vocabulary is in `GLOSSARY-MAP.md` and the glossaries it lists.
- For task-baseline review inputs, bounded Jev calls and independent escalation resolution, see [the review workflow](docs/agents/review-workflow.md).
