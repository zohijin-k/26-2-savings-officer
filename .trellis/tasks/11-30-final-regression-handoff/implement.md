# Execution
1. Verify remote main (df86779ee88e23c260c82019b747c9e49c839179); isolate worktree.
2. Audit 16 modules and uncertain-field flow against code and evidence in parallel.
3. Add failing tests first for proven defects; minimal fixes; CI synthetic coverage.
4. Review contracts and handoff docs; preserve historical evidence.
5. Run sequential full pytest with disk guards, CI critical suites/frontends, real ONNX/API/browser checks and hashes.
6. Independent review; PR; successful GitHub CI; merge and verify final SHA.
Rollback: revert isolated commit(s); no data migrations or operational actions.
