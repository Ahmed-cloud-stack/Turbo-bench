# {{TASK_NAME}}

Harbor / Terminal-Bench benchmark task built and verified by Harbor Benchmark Factory.

## Files
- `instruction.md`: Public problem specification
- `task.toml`: Harbor runtime and isolation limits (`allow_internet = false`)
- `environment/`: Container definition, defective starter `/app/deployed_program.py`, and `/app/samples/`
- `solution/`: Reference solution and `solve.sh`
- `tests/`: Independent test cases, verifier (`verify.py`), and `test.sh`
- `qc_evidence.json`: Machine-auditable qualification gate evidence
