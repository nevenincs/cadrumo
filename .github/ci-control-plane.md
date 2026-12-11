# CI control plane

`dev` is the development branch; `main` is the release branch. Promotion
from `dev` to `main` is a manual decision. There is no merge-gate workflow
or required merge-gate status check.

The native workflow runs on qualifying pull requests, manual dispatch, and
when called by the release proof. Its pull-request lane is advisory and uses
self-hosted runners with admission controls. Fork pull requests require
maintainer approval; workflows do not use `pull_request_target`.

The native workflow's desktop job runs for qualifying pull requests, manual
dispatch and release proof. Its Windows contract and package jobs run only
for manual dispatch and release proof because the Windows runner is shared.
All three are required in the release proof.

The release-please workflow runs on pushes to `main` or manual dispatch. It
proposes releases and dispatches the release workflow, which proves the
release cohort using the native lane, full suites, conformance and channel
verification before publication. The release proof no longer runs the
removed merge gate. Release-please is currently disabled in repository
settings.

Release proof and packaging use the self-hosted fleet, including required
macOS acquisition checks. Publish uses PyPI trusted publishing, updates the
Homebrew tap and Scoop bucket, and publishes the documentation site.

The AEAT corpus staleness and drift reports, code health report, and
documentation availability workflows run by manual dispatch only. GitHub
CodeQL and Dependabot are configured separately in repository settings.

The repository rulesets retain their pull-request and branch protections,
without requiring the removed merge-gate check. The workflow token defaults
to read-only, and checkouts do not persist credentials.

The self-hosted fleet is shared with other workloads. Release pytest jobs pin
their worker count to eight; packaging and acquisition jobs also bound their
parallelism. Measure host load before changing these limits. The Linux and
Windows repository variables `CADRUMO_PACKAGE_AGENT_SOURCE_DIR_LINUX` and
`CADRUMO_PACKAGE_AGENT_SOURCE_DIR_WINDOWS` identify their respective agent
checkouts.
