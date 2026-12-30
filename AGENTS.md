# LedgerBench development instructions

1. Read `AGENTS.md` and `ROADMAP.md` before making changes.
2. Implement only the explicitly assigned subphase.
3. Never automatically proceed to another subphase.
4. Do not implement future functionality prematurely.
5. Preserve existing functionality.
6. Follow SOLID, KISS, DRY, and YAGNI principles.
7. Do not introduce dependencies without justification.
8. Add relevant automated tests for application changes.
9. Never commit credentials, API keys, or secrets.
10. Never execute real financial transactions.
11. Preserve core financial integrity in every mode.
12. Keep AI agents isolated from direct database access.
13. Do not fabricate benchmark results.
14. Report implementation limitations and failures.
15. Never automatically stage, commit, push, or merge.
16. Never mark a subphase complete without developer approval.
17. Update relevant documentation when behavior changes.
18. Stop after completing the assigned scope.

## Verification

- Codex runs the relevant unit and integration tests and checks Ruff linting and formatting.
- Verify migration changes against disposable PostgreSQL when migrations are affected.
- Run full regression or full coverage only when explicitly requested.
- The developer independently runs full regression. GitHub CI remains the final merge gate.
- Reuse successful verification results when the relevant code and configuration have not changed.
- Live provider calls require explicit approval.
- Keep file inspection targeted and reports compact.

## Final report

For every implementation task, include the following in the final report.

- Assigned subphase
- Files created
- Files modified
- Implementation summary
- Architecture decisions
- Dependencies introduced
- Tests executed
- Test results
- Known limitations
- Local verification instructions
- Suggested Git commit message
