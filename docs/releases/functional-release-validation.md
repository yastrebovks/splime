# Functional release verification

`verify-functional-release.yml` is an explicitly scoped, verification-only
workflow. It retains the existing source-signature and component-pin checks,
complete SDK unit-test command, complete Console regression command, deterministic
SDK/Server/Console builds, artifact inventory, real isolated author/registry/
consumer execution and exact-wheel installation on macOS and Linux. It cannot
publish to a package index or container registry. The final macOS L2 additionally
checks the installed private Server wheel, golden scenarios and Personal idle/END.

The existing `publish-to-pypi.yml` workflow, Ruff rules, formatter settings and
strict-mypy settings remain unchanged. Its coordinated static-analysis gate is
separate and can fail while functional acceptance succeeds. Functional evidence
must not be described as a successful strict static-analysis run. Release records
retain both results; a failed runtime test still blocks functional artifacts.

The 0.7 release preparation exposed accumulated style and typing findings, and
also a real undefined-name defect in the Function run-plan endpoint. The defect
is corrected in 0.7.1 with a regression test. Mechanical formatting was checked
against Python ASTs. Remaining style and typing findings need a dedicated
follow-up; there are no new test skips, expected failures or broad type-check
exemptions. This separation does not certify untested branches or model quality.

The published 0.7.0 SDK and signed tag are immutable. Corrected source and package
bytes use 0.7.1, and production deployment requires its exact artifact manifest.
