# Branch Protection Checklist (Phase 3a)

Use this checklist when configuring `main` protection in GitHub.

## Required settings
- [ ] Require pull request before merging
- [ ] Require at least 1 approving review
- [ ] Dismiss stale approvals when new commits are pushed
- [ ] Require conversation resolution before merge
- [ ] Require status checks to pass before merging
- [ ] Require branches to be up to date before merging
- [ ] Include administrators in restrictions
- [ ] Restrict force pushes
- [ ] Restrict branch deletion

## Required CI checks
- [ ] `CI / verify`
- [ ] `CI / docker-build`
- [ ] `CI / browser-smoke`
- [ ] `CI / postgres-pytest`
- [ ] `security-gates / static-security`
- [ ] `security-gates / container-and-fs-scan`
- [ ] `security-gates / backup-evidence-gate`
- [ ] `perf-slo-gates / slo-load-gate`
- [ ] `postgres-multi-instance / probe`
- [ ] `codeql / Analyze python`
- [ ] `codeql / Analyze javascript-typescript`

Note: `quality-gate / gate` runs live API regression + RBAC checks on PRs and pushes to `main`; `phase2-quality-gate / phase2-critical-coverage` is available via manual `workflow_dispatch` (its `>=80%` threshold is enforced on every PR by `CI / verify` via `scripts/coverage_gate.sh`).

## Optional but recommended
- [ ] Require signed commits
- [ ] Require linear history
- [ ] Require merge queue

## Evidence capture
For audit, capture:
1. Screenshot/settings export of branch protection config
2. One passing PR showing required checks
3. Link to workflow run IDs
