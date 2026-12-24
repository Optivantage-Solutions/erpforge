# Security Policy

<!-- SPDX-License-Identifier: Apache-2.0 -->

## Supported versions

Security fixes target the latest `main` branch and the most recent tagged
release (currently the `v0.1.0-beta` public beta).

## Reporting a vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities,
credential leaks, or potential PHI exposure.

Email **security@optivantagesolutions.com** with:

- A short description of the issue and impact
- Affected component paths (Terraform module, workflow, CLI, runtime)
- Reproduction steps that do **not** include real PHI or production secrets
- Your preferred contact for follow-up

We aim to acknowledge reports within a few business days.

## HIPAA boundary (important)

This platform can deploy a **HIPAA-oriented overlay** (`profile: hipaa` on
`mode: dedicated` with `hipaa-overlay`). That does **not** by itself make a
deployment HIPAA-compliant or constitute legal advice.

Operators remain responsible for:

- Executing a Business Associate Agreement (BAA) with AWS (and any subprocessors)
- Administrative, physical, and organizational safeguards
- Correct tenant isolation — **PHI must never run on `shared-host`**
- Staging refreshes that neutralize PHI (`runtime/neutralize`)
- Access control, audit review, and incident response

`erpforge validate` and Terraform variable validation **reject**
`mode: shared-host` combined with `profile: hipaa`. Do not bypass these
guardrails.

## Hardening expectations

- No SSH (port 22) on app hosts — SSM Session Manager / SendCommand only
- IMDSv2 required on EC2
- RDS `publicly_accessible = false` with `rds.force_ssl = 1`
- S3 backup buckets: private, versioned, encrypted, TLS-only policies
- Secrets in AWS Secrets Manager — never in git
- Platform CI runs without AWS credentials

## Safe disclosure artifacts

When sharing logs or agent transcripts, use `erpforge logs` (production streams
are always redacted) and avoid pasting Secrets Manager payloads, dump files, or
filestore contents into tickets.
