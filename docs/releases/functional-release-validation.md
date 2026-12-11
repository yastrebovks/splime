# Functional release verification

`verify-functional-release.yml` is an explicitly scoped, verification-only
workflow. It retains the existing source-signature and component-pin checks,
complete SDK runtime suite excluding the existing Docker marker, complete Console regression command, deterministic
SDK/Server/Console builds, artifact inventory, real isolated author/registry/
consumer execution and exact-wheel installation on macOS and Linux. It cannot
publish to a package index or container registry. The final macOS L2 additionally
checks the installed private Server wheel, golden scenarios and Personal idle/END.

Hosted macOS installation checks use the standard macOS 15 Intel runner after
the hosted ARM64 pool failed to allocate a runner. The complete final macOS L2
runs on the owner's native Apple Silicon Mac. These are separate recorded
platform results; hosted Intel evidence is not presented as hosted ARM64 evidence.
All dependency combinations and installation-test commands are retained.

The existing `publish-to-pypi.yml` static-analysis commands, Ruff rules, formatter
settings and strict-mypy settings remain unchanged. Its static-analysis gate is
separate and can fail while functional acceptance succeeds. Functional evidence
must not be described as a successful strict static-analysis run. Release records
retain both results; a failed runtime test still blocks functional artifacts.

The 0.7 release preparation exposed accumulated style and typing findings, and
also a real undefined-name defect in the Function run-plan endpoint. The defect
is corrected with a regression test. Console source-preview declarations are
also kept coherent without weakening artifact verification. Unnecessary mechanical
formatting was reverted: source text itself is data for recipe identity, approval
size limits and historical provenance. AST equivalence does not establish
compatibility of these byte contracts. Remaining style and typing findings need a dedicated
follow-up; there are no new test skips, expected failures or broad type-check
exemptions. This separation does not certify untested branches or model quality.

The published 0.7.0 and 0.7.2 SDKs and signed tags are immutable. Corrected source
and package bytes use 0.7.3, and production deployment requires its exact artifact
manifest. The coordinated test environment installs the exact published SDK and
pinned Server noneditably, invokes pytest with an absolute interpreter and no
source import override, and resolves Node and Chrome before the SDK suite. It
includes the seven existing smoke tests. Docker acceptance is recorded separately
for the explicitly authorized release images. Synthetic unit targets never count
as physical hardware qualification; an unsupported target still fails closed.
