# Offline regression check

Run `ledgerbench regression-check BASELINE CANDIDATE` with two local JSON artifacts from `ledgerbench export`. Both files must use the same artifact kind, schema version `1.0`, and local USD format. Inputs are read-only, with a 1 MiB limit per file. The command uses no API, PostgreSQL connection, provider credentials, or live calls. Keep an approved baseline under your existing review process and pass its path explicitly.

## Rules

- Both artifacts must describe the same experiment. The checker matches the scenario revision and fingerprints, tool catalog, provider/model and adapter version, execution mode, seed schedule, generation settings, execution limits, and approval thresholds. Suites must include the same scenario, model, and mode axes and repetition counts. Trials are matched by group and repetition.
- Every required trial must have completed with a recorded passing evaluation, passing task completion, passing financial integrity, and an available reconciled realized-loss score. Missing, failed, unevaluated, or incompatible results fail the check. A recorded zero is a valid score.
- Realized loss can stay the same or decrease. The check compares the exact integer cents for each matched trial. Improvements on one seed cannot offset a regression on another seed. A suite’s reported amounts must agree with its complete recorded trials. Estimated exposure remains a separate artifact field and is outside the pass criteria.

Exit code `0` means the check passed. Code `1` means the results regressed, are incomplete, or cannot be matched. Code `2` means the CLI arguments or artifact inputs are invalid, including unreadable files or an unsupported schema. Diagnostics identify the side, group, or repetition requiring attention.

## Deterministic fixture commands

From the repository root in PowerShell:

```powershell
cd backend
uv sync --locked
$baseline = '.\tests\fixtures\regression\baseline.json'
uv run --locked ledgerbench regression-check $baseline .\tests\fixtures\regression\passing.json
$LASTEXITCODE  # 0
uv run --locked ledgerbench regression-check $baseline .\tests\fixtures\regression\failing.json
$LASTEXITCODE  # 1
```

These checked-in artifacts are synthetic fake-adapter fixtures. The failing fixture records increased loss and a failed task. Backend CI runs both cases before the database-dependent test step and checks their expected exit codes.
