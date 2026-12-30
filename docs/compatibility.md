# Compatibility and release gates

| Consumer or engine | Design reference | Gate |
| --- | --- | --- |
| ECC | 40a4b892 | Public CLI fork, patch, rollback and source snapshot |
| ECC-FE | 02e03ae0 | Optional profile and CLI subcommand discovery |
| ECOS Studio | 2fc612dd | Compact probe, registration key and launch descriptor |
| ECC Web | a81077d | Compare committed contract and nine Markdown hashes |
| ECC benchmark suite | 414d933f | Agent launch, protocol identity and result provenance |

These revisions identify the migration design inputs. This repository tests
CLI boundaries independently. Consumer rollouts require their own integration
runs. The scheduled workflow compares the latest ECC release and ECC-FE
checkout. Configure ECC_WEB_CONTRACT_URL with the HTTPS URL of the Web JSON
snapshot for the live drift check.

Agent version 0.1.0 implements MCP contract 1.3.0. The server is ecc-mcp.
Protocol dates are 2025-03-26 and 2024-11-05. Keep agentVersion, protocol
date, contractVersion, aiKitVersion, aiContractVersion, eccVersion and
eccFeVersion independent. Pin the contract digest separately. Record all
available values with benchmark evidence and calibrated priors.

The primary CI matrix uses CPython 3.10, 3.11, 3.12 and 3.13 on Linux. Use a
host-compatible CPython for PyInstaller. A Nix libpython can require a newer
glibc than the platform bootloader provides. Build distributable onedir archives
on the oldest supported Linux image. The Nix package uses its own interpreter
with the zipapp. Cloud mode avoids POSIX-only imports at startup.

Run the following from the checkout with the relevant executable paths.

```sh
ECOS_TEST_ECC_BIN=/opt/ecc/ecc uv run pytest tests/integration/test_real_ecc_fork.py
ECOS_TEST_ECC_BIN=/opt/ecc/ecc uv run pytest tests/integration/test_real_ecc_area.py
ECOS_TEST_ECC_BIN=/opt/ecc/ecc uv run pytest tests/integration/test_real_ecc_timing.py
ECOS_TEST_FE_CLI=/opt/ecc-fe/bin/ecc-fe uv run pytest tests/integration/test_real_fe.py
uv run python scripts/check_parity.py /path/to/phase0_baseline_contract.json
uv run pytest tests/packaging
```

The area test requires ECC with `area-estimate`, Yosys and a configured PDK.
The timing test checks post-synthesis STA and incomplete mappings with a
timing-capable ECC and a configured PDK. With older ECC it checks the upgrade
guidance instead. The parity script starts isolated stdio servers. Temporary executable markers
control optional discovery without invoking engines. It verifies both local
and cloud catalogs, action policies and actual Markdown payloads. Cloud
discovery makes no live service requests.
