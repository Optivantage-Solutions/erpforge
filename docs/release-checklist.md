# Release checklist (public beta `v0.1.0-beta` → stable `v1.0.0`)

<!-- SPDX-License-Identifier: Apache-2.0 -->

ErpForge was published as a **Public Beta** with the `v0.1.0-beta` pre-release.
This list tracks what was done for the beta and what remains before a stable
`v1.0.0`.

**Identity settled:** the product is **ErpForge** (`Optivantage-Solutions/erpforge`).
The live AWS sandbox deploy + `hipaa-audit` (§4) were completed before the
public beta; unchecked items below are tracked toward `v1.0.0`.

## 1. Identity & trademark

- [x] Final **trademark-safe** product name and GitHub repo slug chosen:
      **ErpForge** / `Optivantage-Solutions/erpforge`
- [x] Confirm CLI (`erpforge`), MCP (`erpforge-mcp`), Terraform module names, and
      sample domains do **not** use the trademarked ERP vendor name as a brand
- [ ] Re-run the CI “Trademark safety” job locally / on `main`
- [x] Update README title, Apache license copyright holder line, and contact
      emails in `SECURITY.md` / `CODE_OF_CONDUCT.md` (`security@optivantagesolutions.com`)

## 2. Secrets & PII scan

- [ ] `git log --all --full-history` spot-check for accidental credentials
- [ ] Grep for `AKIA`, private keys, `.pem`, `BEGIN RSA`, Slack/GitHub tokens
- [ ] Confirm `.gitignore` covers `.env`, `*.tfstate*`, dumps, filestore tarballs
- [ ] No real customer names, emails, or PHI in examples/fixtures
- [ ] Example passwords only appear as placeholders (`changeme` / generated)

## 3. HIPAA boundary

- [ ] Documented: PHI only on `dedicated` + `hipaa-overlay`
- [ ] Terraform `shared-host` rejects `profile = "hipaa"`
- [ ] `erpforge validate` rejects `mode: shared-host` + `profile: hipaa`
- [ ] Pytest coverage for both guardrails is green on CI
- [ ] `docs/hipaa-compliance-map.md` reviewed for accuracy (not legal advice)

## 4. First live AWS sandbox

- [ ] Apply `infra/terraform/examples/dedicated-standard` in a sandbox account
- [ ] Apply `infra/terraform/examples/dedicated-hipaa` in a sandbox account
- [ ] Apply `infra/terraform/examples/shared-host` with ≥4 demo tenants
- [ ] SSM Session Manager login works; port 22 closed
- [ ] Deploy Community image via OIDC + SSM workflow (or scripted dry-run then apply)
- [ ] Run `erpforge hipaa-audit --apply` against the HIPAA sandbox and archive JSON
- [ ] Confirm per-tenant S3 backup buckets are private + TLS-only
- [ ] Tear down or isolate sandbox resources after verification

## 5. Docs & community files

- [ ] `README.md` reflects all four phases complete
- [ ] `docs/migration-from-odoosh.md` smoke-tested against a Community dump
- [ ] `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md` present with real contacts
- [ ] `LICENSE` is Apache-2.0 and intentional

## 6. CI & packaging

- [ ] All Phase 1–4 CI jobs green on `main` with **zero AWS credentials**
- [ ] Shared-host OpenTofu fmt/validate + tflint + checkov clean
- [ ] Shared-host Compose config + `shared-tenant` pytest green
- [ ] Agent pytest includes shared-host validation cases
- [ ] actionlint + shellcheck clean

## 7. Tag & publish

- [x] Publish clean public repository `Optivantage-Solutions/erpforge`
- [x] Tag annotated pre-release: `git tag -a v0.1.0-beta -m "v0.1.0-beta"` and push tags
- [x] Create GitHub Pre-Release `v0.1.0-beta` notes summarizing Phases 1–4
- [ ] Tag stable release `v1.0.0` once the remaining items are complete
- [ ] Announce install path: `pip install erpforge` / clone URL / tofu modules

## Module release procedure

- [x] Document the [module release procedure](module-releases.md) and add a pre-upgrade check. On December 30, 2026, `erpforge_entra_sso` 1.6.2 code was on disk before the `homecare_*` upgrade, and the shared registry load hit the missing `entra_home_greeting` column. Upgrade module by module in order: put each module's new code on disk only for its own upgrade step, or upgrade every module whose code changed in one `-u` run.

## 8. Post-public watch

- [ ] Monitor issues for secret-scan false positives and trademark complaints
- [ ] Rotate any sandbox credentials used during pre-public testing
- [ ] Schedule follow-up: docs site, 18→20 upgrade runbooks, packing guides
