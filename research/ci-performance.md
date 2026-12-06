# GitHub Actions CI performance

The baseline is the `check (tools/check.sh)` job on pull requests and pushes to `main`. It
checks out the workflow commit, selects Python 3.12 and Node 22, installs Ruff, downloads
and verifies the pinned Blender 4.5.14 Linux archive, runs the complete default check suite,
and uploads `.scratch/ci-checks` even on failure. The default CI suite includes the configured
showcase checks and their tamper controls. The separate Pages workflow packages tracked showroom
files and deploys on `main`. Its checkout and Python setup serve that package job.
[CI workflow](../.github/workflows/ci.yml), [Pages workflow](../.github/workflows/pages.yml),
[check tiers and evidence format](../CONTRIBUTING.md#the-check-to-run-before-a-pr).

## Reading timings

Use the workflow-job API's per-attempt job and step timestamps to attribute time to runner
setup, checkout, interpreter setup, Ruff installation, Blender provisioning, the check suite,
evidence upload and post-job steps. Measure execution from job start to completion and track the
delay before job start separately. Compare like-for-like events, workflow versions and runner
images. The job's `Set up job` log identifies the image revision used. Individual check
durations in `results.json` can overlap. Use the check coordinator's `elapsed_seconds` for
its wall time and `started_seconds` plus row durations to see which checks overlap. For
candidate changes, repeat the baseline and candidate on equivalent inputs, distinguish warm
restores from cold runs, and measure the time until the CI check reports its result.
[Workflow-job REST API](https://docs.github.com/en/rest/actions/workflow-jobs#list-jobs-for-a-workflow-run-attempt),
[runner image metadata](https://docs.github.com/en/actions/concepts/runners/github-hosted-runners#preinstalled-software-for-github-owned-images),
[check evidence format](../CONTRIBUTING.md#the-check-to-run-before-a-pr).

## Options and constraints

- **Checkout.** Both workflows already use `actions/checkout@v4` at its default `fetch-depth: 1`.
  Setting it explicitly saves no work. Sparse checkout would change the files available to
  the verifier and would need proof of complete coverage across all tracked inputs. A Git
  object filter can defer blobs, but a full worktree still needs its visible file contents.
  Keep the workflow ref and commit identical in comparisons.
  [Checkout v4 inputs](https://github.com/actions/checkout/blob/v4/action.yml).
- **Interpreter and package setup.** The Python and Node actions already probe the hosted
  tool cache for matching versions and can download on a miss. Removing them would make the
  checks depend on the runner image's default PATH, which changes with image updates. The
  workflow installs Ruff, and the Node checks require no npm install. A package cache has
  little clear work to remove until the Ruff step shows a material cost. Any proposed cache
  key must bind the relevant locks, toolchain versions and configuration.
  [Setup Python v5](https://raw.githubusercontent.com/actions/setup-python/v5/README.md),
  [setup Node v4](https://raw.githubusercontent.com/actions/setup-node/v4/README.md),
  [GitHub-hosted runner images](https://docs.github.com/en/actions/concepts/runners/github-hosted-runners#preinstalled-software-for-github-owned-images),
  [CI prerequisites](../CONTRIBUTING.md#prerequisites).
- **Blender download.** If the archive transfer dominates, benchmark restoring the vendor
  archive from a cache keyed by release SHA-256, platform and architecture, with a vendor
  download on cache miss. Verify the pin and extract on both paths. A corrupt archive must
  fail verification before any Blender invocation. Compare restore, hashing, extraction and
  any save overhead against the current download, hashing and extraction. A pull request can
  restore a default-branch cache, while a cache it creates is scoped to that PR's merge ref.
  [Pinned archive and hash](../.github/workflows/ci.yml),
  [cache matching and branch scope](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching).
- **Parallelism.** The check coordinator already runs audited independent checks concurrently
  and schedules Blender, shared receipt writers and other exclusive checks alone. Splitting the
  job duplicates checkout or setup on clean hosted runners and adds a fan-in dependency. A
  dependent job skips after a failed or skipped dependency by default. An equivalent split would
  need to preserve the CI status check, exact check set, failure aggregation and evidence
  upload. Artifact v4 also requires unique names when multiple jobs upload. An alternative to
  measure if provisioning dominates is overlapping Blender provisioning with independent setup
  in the same job. GitHub's background steps keep separate logs and surface failures at `wait`.
  Any such experiment must wait for prerequisites before validation, preserve visible failures
  and account for shared runner CPU and I/O.
  [Check scheduling](../CONTRIBUTING.md#the-check-to-run-before-a-pr),
  [clean runner images](https://docs.github.com/en/actions/concepts/runners/github-hosted-runners),
  [job dependency semantics](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idneeds),
  [background steps](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idstepsbackground),
  [artifact v4 naming](https://github.com/actions/upload-artifact/blob/v4/README.md#not-uploading-to-the-same-artifact).

These source findings establish feasibility and constraints. A workflow change needs measured savings
of roughly 5–10% or more on the CI critical path, together with parity in verification,
failure and evidence behavior.

## Measured dependency graph

```text
CI: runner → checkout → Python → Node → Ruff → Blender → checks → evidence upload
Pages: runner → checkout → Python → package → upload → deploy (main only)
```

CI and Pages start independently when their triggers match. On a pull request, Pages stops at
packaging. The latest pre-change main and pull request needed 153s and 176s for CI, versus 88s
and 70s for Pages respectively. In four baseline CI attempts, runner setup took 0–3s after the
job was assigned, shallow checkout took 48–55s, Python and Node setup took 0–4s combined, Ruff
installation took 2–5s, Blender provisioning took 10–11s, and the check suite took 75–102s.
Evidence upload took 1s in all four attempts. Pages spent 60–61s in checkout, 1s in packaging,
and 3s uploading on main. The main deploy job took 11s, including 1s for Pages configuration and
6s for deployment. The REST API rounds step timestamps to whole seconds. The October comparison
runs show the same dependency graph with a larger pre-Redline-removal corpus and are excluded from
the before/after samples. [Baseline main CI][base-main], [baseline PR CI][base-pr],
[baseline main Pages][pages-main], [baseline PR package][pages-pr].

Inside the baseline check suite, `dealership_freshness` took 32.5s on main and 33.5s on the PR.
It runs alone because it creates its own process pool. Before it, the suite spends roughly 44–48s
on several groups, including a group held open by the factory-colour and MC3 EE tests. The overall
suite uses the four-worker coordinator and recorded 136 passed checks, with 81 checks outside its
existing default scope. [Check coordinator](../tools/run_checks.py),
[baseline manifests and per-check logs][base-main].

## Iteration 1 — Overlap Blender provisioning with checkout

The provisioning command starts from the runner's temporary directory and uses GitHub's native
background step. CI waits for that step after checkout and language setup. The Blender URL, pinned
SHA-256, extraction and evidence upload commands are unchanged. In the first candidate run the
provisioning and checkout steps started at the same timestamp. Provisioning took 9s and the wait
took 0s at API resolution. This removes the standalone Blender step from the critical path. It can
start a download even when a later checkout or tool setup fails. [Candidate run][overlap],
[GitHub background steps](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#jobsjob_idstepsbackground).

The checksum control changed one digit of the expected digest on the draft PR. The live `sha256sum` log recorded `blender.tar.xz: FAILED`. GitHub marked
provisioning and the wait as failed, skipped `tools/check.sh`, and ran the `always()` evidence
upload step. The job failed. The exact digest was restored before the next benchmark.
[Hosted checksum control][bad-pin].

The first candidate's artifact matched the baseline's 136 ordered check names, commands, exit
codes, statuses, scheduling flags and log names. It retained all 81 `not_run` names and had no
pending rows. Both Blender commands used `/home/runner/work/_temp/blender-4.5.14-linux-x64/blender`
and passed. GitHub executed the new syntax successfully. Local `actionlint` 1.7.12 cannot parse
`background` or `wait`. That version runs outside the repository's CI gate. [Candidate artifact][overlap],
[actionlint support issue](https://github.com/rhysd/actionlint/issues/693).

## Iteration 2 — Keep the existing bake batch size

The serial `dealership_freshness` check sends independent bakes to four worker processes on the
hosted runner. A candidate tested one model per dispatch, down from 16. The six existing
`test_build_dealership.py` tests passed, including the ordered-result and error-order control.
A local four-worker sweep alternated batch sizes 16, 1, 4 and 8 and then reversed the order. All
eight runs reproduced the committed compiled output. Several measurements varied sharply, so
the sweep did not establish a reproducible gain. On GitHub the single-model candidate's
freshness check took 42.7s versus 42.4s in the nearby overlap run, and both ran the same 136
checks successfully. The run finished 6s earlier overall because the pre-check phase started
7s sooner. Batch-size tuning was reverted. [Overlap rerun][overlap-2], [single-model candidate][bake].

## Before and after

End-to-end starts at the API's `run_started_at` for each attempt and ends at the completed run's
`updated_at`. Pre-check time ends when the `tools/check.sh` step starts. All samples ran on
hosted Linux with Python 3.12.16 and Node 22.23.5. No dependency, build or Blender archive cache
was added, so each sample downloaded and verified Blender anew.

| Attempt | End-to-end | Pre-check | Check step | Blender wait |
| --- | ---: | ---: | ---: | ---: |
| [Main baseline][base-main] | 153s | 66s | 83s | 10s serial provisioning |
| [Main baseline rerun][base-main-2] | 178s | 70s | 102s | 11s serial provisioning |
| [PR baseline][base-pr] | 176s | 81s | 89s | 11s serial provisioning |
| [PR baseline rerun][base-pr-2] | 150s | 69s | 75s | 10s serial provisioning |
| [Overlap PR][overlap] | 144s | 57s | 81s | 0s |
| [Overlap PR rerun][overlap-2] | 173s | 65s | 104s | 0s |

The median fell from 164.5s to 158.5s across all baseline events and from 163s to 158.5s for PRs
alone. These are small, variable samples. In both candidate attempts the 9–11s provisioning
step completed during checkout. That removes the old standalone 10–11s provisioning stage.
The comparison script matched the complete check manifests and all log names across the four
baselines and the two overlap attempts. Every manifest had 136 passes, zero failures or skips,
and zero pending rows.

## Controlled follow-up and decision

Eight interleaved serial/overlap pairs ran in one benchmark workflow. Each job used a fresh
GitHub-hosted runner, the same checkout, the same default tool setup, and the exact commands
from its production scheduling variant. The job log records the Ubuntu image revision and
resolved action SHAs. The manifest records the checkout, Python and Node runtime, and all
136 passing checks. Each job installed the same Ruff release and downloaded and pinned the
same Blender archive. Pairs matched the ordered check commands and outcomes, all 81
existing exclusions, and the complete log inventory. The temporary workflow files are
available at the benchmark revision.
[Hosted benchmark](https://github.com/nicolas-found42/carmodels/actions/runs/47602863388/attempts/1).

Queue time is the job creation-to-start interval. Execution is the job start-to-completion
interval. Wall time below sums those intervals. All values use GitHub’s second-resolution
job timestamps. Pair labels were assigned before the jobs ran. Fresh runners isolate local
state. The concurrent runs can still share GitHub and vendor service load.

| Pair | Queue, serial → overlap | Execution, serial → overlap | Wall, serial → overlap |
| --- | ---: | ---: | ---: |
| 01 | 2 → 1s | 216 → 160s | 218 → 161s |
| 02 | 1 → 1s | 172 → 145s | 173 → 146s |
| 03 | 2 → 1s | 196 → 139s | 198 → 140s |
| 04 | 1 → 1s | 168 → 180s | 169 → 181s |
| 05 | 1 → 2s | 142 → 161s | 143 → 163s |
| 06 | 2 → 1s | 217 → 162s | 219 → 163s |
| 07 | 2 → 2s | 210 → 161s | 212 → 163s |
| 08 | 1 → 2s | 140 → 135s | 141 → 137s |

The overlap was faster in 6/8 execution pairs. Marginal execution medians
were 184s serial and 160.5s overlap.
The median paired change (overlap minus serial) was -38s
(-19.5%). The median paired setup change
was -10s and the suite change was -20.5s.
Queue medians were 1.5s and 1s.
The retention criterion, set before the run, was faster execution in at least seven of
eight pairs with all 136 checks preserved.

The benchmark missed the criterion, so production restores serial Blender provisioning.
The pinned runtime, verification command and evidence upload keep their existing behavior.

## Remaining critical path

Checkout still takes about 50s with a depth-one clone. The initial checkout's tracked tree
contains about 3.66 GiB of logical file contents. That value describes the tree size and does
not measure Git pack transfer. CI needs the complete checkout for repository-wide verification.
The check suite still takes about 80–104s in the candidate, with 32–42s for the mandatory
freshness rebuild. Ruff, toolchain setup and evidence upload are short compared with either.

Further material improvements would come from a smaller fully verified asset checkout, faster
runners, or isolating the freshness rebuild in its own job. Isolation would repeat the full
checkout and need a way to preserve aggregate failure semantics and the evidence manifest.
Pages remains independent and finished ahead of CI in both co-triggered baselines.

[base-main]: https://github.com/nicolas-found42/carmodels/actions/runs/47599550562/attempts/1
[base-pr]: https://github.com/nicolas-found42/carmodels/actions/runs/47599260316/attempts/1
[pages-main]: https://github.com/nicolas-found42/carmodels/actions/runs/47599550488
[pages-pr]: https://github.com/nicolas-found42/carmodels/actions/runs/47599260308
[overlap]: https://github.com/nicolas-found42/carmodels/actions/runs/47600233233/attempts/1
[bad-pin]: https://github.com/nicolas-found42/carmodels/actions/runs/47600478660
[base-main-2]: https://github.com/nicolas-found42/carmodels/actions/runs/47599550562/attempts/2
[base-pr-2]: https://github.com/nicolas-found42/carmodels/actions/runs/47599260316/attempts/2
[overlap-2]: https://github.com/nicolas-found42/carmodels/actions/runs/47600233233/attempts/2
[bake]: https://github.com/nicolas-found42/carmodels/actions/runs/47600567704
