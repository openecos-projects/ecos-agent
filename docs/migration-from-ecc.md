# Migrating an existing ECC client

1. Install ecos-agent alongside the current compiler. Record the exact compiler
   and gateway paths and save the existing configuration for rollback.
2. Run `ecos-agent probe --json`. Verify the digest, available profiles and
   engine versions. Set ECOS_ECC_BIN or --ecc-bin explicitly if two compilers
   are installed.
3. Replace the launch command and preserve the existing project, policy,
   transport and token environment arguments.

| Previous launch | Independent launch |
| --- | --- |
| ecc mcp --project . | ecos-agent mcp --project . |
| python -m ecc_agent --mode local | python3 -m ecos_agent mcp --mode local |
| ecc-mcp --policy candidate | ecc-mcp --policy candidate from the new installation |
| ecc mcp --mode cloud ... | ecos-agent mcp --mode cloud ... |

4. Inspect the resolved ecc-mcp path to catch stale editable installs. Regenerate
   external snippets with ecos-agent config. Public keys are ecos-ecc or
   ecos_ecc. Preserve Studio's internal ecc key and disabled tool list.
5. Test initialize, tool and prompt discovery, then read a known report.
   Check serverInfo.name against ecc-mcp and serverInfo.version against the
   package. A comparison to the contract version will fail.
6. Leave .ecc_agent_tuning/ and .ecc-agent-sim/ in the project. Finish outstanding
   work with its original provider. Archive legacy receipts without owner
   metadata before starting a new standalone session. The new worker refuses
   ambiguous ownership.
7. Move scripts and benchmarks to structured argument arrays, pin the
   verified release and run the [compatibility gates](compatibility.md).
   Retire the old launcher only after all consumers have switched.

For rollback restore the previous pinned launch and configuration after
stopping new submissions. Reconcile any in-flight work with its recorded
owner before resuming. Never switch providers automatically.
