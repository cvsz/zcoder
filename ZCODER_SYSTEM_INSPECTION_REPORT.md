# ZCoder system inspection and release checklist

Checked 25 December 2026 (Thailand time) against `main` commit `ad1d836b9d8d7b0787622c7d93540ccebfe8891a` (merged PR #284). Source version 1.60.9 is not production-qualified.

## Verified evidence

- All eight pull-request workflows on #284 passed. All seven post-merge push workflows on the new SHA also passed, including report-only Release Gate.
- A clean local checkout built wheel and sdist; the isolated base-wheel CLI reported 1.60.9, and Pillow was absent. `ruff check .` passed.
- A clean base wheel failed `zcoder --rag-list --rag-tenant ci-smoke` because NumPy was not an explicit runtime dependency. A separate patch updates the dependency manifest, lock, and isolated-wheel regression check; independent review and hosted checks remain necessary.
- `python scripts/release_gate.py --check` exited 1: `VERSION_INTEGRITY`, `TEST_ACCOUNTING`, `PITR`, `SECURITY`, and `FINAL` remain UNKNOWN. Report-mode workflow success does not qualify production.

## Release queue

1. Confirm main CI and exact-head checks for remaining PRs. #283 has seven merge conflicts and includes stale source changes outside its documentation scope; this report is a documentation-only replacement based on main. #280 and #281 require current-base CI and independent review before merging.
2. Integrate only reviewed changes with signed commits and required checks. Recheck wheel CLI, RAG, and supply-chain evidence against the final candidate.
3. Operations must verify production WAL continuity, an isolated recovery, and application data validation, then submit schema-v2 candidate-bound `ZCODER_PITR_EVIDENCE_JSON` through the protected Actions variable. Follow [GitHub Governance](docs/operations/GITHUB-GOVERNANCE.md) and [DR rehearsal](docs/operations/dr-rehearsal.md). Local drills do not qualify production. Do not commit evidence into the candidate it attests.
4. After all applicable hosted checks finish, import exact-candidate evidence with `scripts/import_release_evidence.py --await` and require `scripts/release_gate.py --check` to pass before any tag or release. Local builds do not publish anything.
5. Verify the PyPI Trusted Publisher configuration (`cvsz/zcoder`, workflow `zcoder-pypi.yml`, environment `pypi`). Do not publish merely to diagnose access. Recheck the optional PPTX advisory and validate only used external integrations without exposing credentials.

This inspection does not establish production backup or external provider health, and does not authorize deployment or publication.

## Follow-up on 25 December 2026

The inspection above records the original baseline. Main has since integrated #289 (Windows-portable tracked paths), #288 (read-only PR automation), #290 (SQLite lease timing and generation-fenced renewal/finalization), and #285 (NumPy runtime dependency and isolated base-wheel RAG smoke checks), through commit 2a3c12129342556914f77cf2f23384a731819058. The earlier RAG startup failure is corrected; an isolated Python 3.13 wheel of the reviewed candidate ran version and RAG-list commands successfully while Pillow remained opt-in. The updated worker rejects stale lease generations, including reused worker IDs. Native Windows checkout portability was verified on the #289 candidate. These are scoped improvements, not confirmation of production readiness. The final candidate still requires exact-head hosted checks and independent review, the production PITR evidence, and all release gates described above. Keep subsequent installer work separate from this documentation-only PR.
