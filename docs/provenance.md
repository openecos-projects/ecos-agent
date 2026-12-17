# Provenance

The first commit imports openecos-projects/ecc @ 40a4b8928fe62af48f0d736beaa20ac8233735c9
under Apache-2.0, preserving upstream copyright and license notices. The original
[tree](https://github.com/openecos-projects/ecc/tree/40a4b8928fe62af48f0d736beaa20ac8233735c9)
and this repository's first commit provide the unmodified reference. Later
commits rename, split and adapt the files for independent distribution.

| Original and import path | Destination or replacement |
| --- | --- |
| LICENSE, .gitignore | repository root |
| ecc_agent/AGENTS.md | root development guidelines |
| ecc_agent/__init__.py, __main__.py | src/ecos_agent/ |
| ecc_agent/main.py | cli/ and bootstrap.py under src/ecos_agent |
| ecc_agent/mcp/* | protocol/ and core/ |
| ecc_agent/policy.py | security/ |
| ecc_agent/playbooks/* | knowledge/ |
| ecc_agent/cloud/* | adapters/cloud/ and rest/ |
| ecc_agent/tools/schema.py, contract.py | contracts/ and shared helpers |
| ecc_agent/tools/runner.py, local_project.py | runtime/ and adapters/ecc_backend/client.py |
| ecc_agent/tools/local_fe.py | adapters/ecc_frontend/ |
| ecc_agent/tools/local_files.py, source_text.py, local_fastcheck.py, local_sim.py, vcd.py | adapters/rtl/ |
| ecc_agent/tools/local_tune.py, tuning/* | sessions/ and standalone/ |
| ecc_agent/tools/ remaining modules | adapters/ecc_backend/ with local_ prefix removed |
| test/ecc_agent/test_*.py | tests/unit/ with unchanged filenames |

The later black-box test adapts the scenario from
test/cli/project/test_managed_workspace_fork_cli.py at the same revision.
