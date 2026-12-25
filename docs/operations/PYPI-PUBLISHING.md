# ZCoder PyPI publication runbook

The workflow is `.github/workflows/zcoder-pypi.yml` (**Publish ZCoder to PyPI**).
A tag push or an ordinary branch push cannot upload anything to PyPI. This is
separate from the GitHub Release and container workflows, whose tag triggers
are unchanged. Do not create or move a release tag just to validate PyPI.

## Validate (default, no PyPI upload)

1. Confirm the reviewed candidate is the intended commit on `main`, with
   its hosted checks green. Copy the full 40-character SHA.
2. In Actions → Publish ZCoder to PyPI → Run workflow, select `main`.
   Enter the exact candidate SHA and prospective stable tag (for example,
   `v1.60.9`), matching `pyproject.toml`. Choose `validate`.
3. The runner checks the dispatched commit and version, imports exact
   hosted evidence, reports production qualification without enforcing it,
   builds one wheel and one source distribution, and runs strict Twine
   validation. It retains those distributions as a GitHub Actions artifact.
   No PyPI authentication, OIDC token, or upload is performed. A successful
   validation is **not** production release approval.

## Configure Trusted Publishing before public publication

These are administrator prerequisites, not assumptions that protection is
already configured. Do not register the pending publisher or submit public
packages until the owner authorizes it.

- Verify the project name is available or belongs to the intended PyPI
  account. If not yet created, sign in to the authorized account, open
  [pending publishers](https://pypi.org/manage/account/publishing/) and
  use the GitHub Actions fields: project `zcoder`, owner `cvsz`, repository
  `zcoder`, workflow `zcoder-pypi.yml`, environment `pypi`. Pending
  publishers expire if unused; register close to authorized release time.
  For an existing authorized project, configure the same workflow as a
  project Trusted Publisher instead. Do not use long-lived API tokens.
- In the repository's GitHub environment **pypi**, configure a required
  independent reviewer, prevent self-review, and permit deployment only
  from the protected `main` branch (not tags or untrusted branches).
  Verify applicable GitHub branch/ruleset settings and protect release tags
  against moving or deletion. Do not proceed unless these controls are in place.
- Confirm the exact candidate has genuine current Operations-attested
  schema-2 production PITR evidence supplied through
  `ZCODER_PITR_EVIDENCE_JSON` as defined by the existing release gate.
  A successful local/synthetic drill or green CI does not replace it.

## Public publication (explicit authorization)

Select `main`, mode `publish`, the exact candidate SHA and the stable existing
release tag. These must identify the same source commit/version. The workflow
fails closed unless the remote tag resolves to that SHA, all exact hosted
checks qualify, and `release_gate.py --check` accepts production evidence.
The tag is checked again after environment approval. The upload uses the
verified artifact and a short-lived Trusted Publishing token only in the
separate protected publish job. The publisher job does not check out or run
repository code. Do not rerun blindly if a version already exists; inspect
the published distribution and hashes first.

After publication, verify [the project page](https://pypi.org/project/zcoder/),
the expected version, distribution names and SHA-256 checksums, and the PyPI
provenance against the approved candidate. Publication is permanent for that
version; do not use this workflow in place of local or test validation.
