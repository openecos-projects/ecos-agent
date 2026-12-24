# Changelog

## 0.1.0 (unreleased)

- Extracted the headless gateway from ECC at 40a4b892 under Apache-2.0.
- Added the ecos-agent command, compact probe, public client configurations,
  contract export and verification. Retained ecc-mcp and both v1 protocol dates.
- Published Contract 1.0.0 with 28 core tools, two local capability gates and
  nine playbooks. Server initialization now reports the implementation version.
- Added local Stage A synthesis and PDK inspection in Contract 1.1.0,
  bringing the core catalog to 30 tools.
- Added local `ecc_timing_estimate` and pre-P&R timing guidance in Contract
  1.2.0, bringing the core catalog to 31 tools.
- Added standalone session ownership, bounded subprocess I/O, environment
  filtering, guarded project updates, zipapp, Linux onedir and Nix packaging.
- Updated [standalone ECC tuning](docs/local-tuning.md) to select trials from
  measured timing and physical violations. On ICS55 v2, reductions in core
  utilization require routing congestion evidence and stop at 0.40.
- Added optional ECC parameter previews and project comparisons, checks for
  changes to the ECC executable and candidate inputs, and separate session
  results for improvement over baseline and goal attainment.

Review the [migration checklist](docs/migration-from-ecc.md) before switching clients.
