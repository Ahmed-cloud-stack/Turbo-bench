# Redis RDB streaming reader

## Purpose
Repair a stdlib-only Redis RDB converter with encoding, checksum, streaming and throughput constraints.

## Package contents
- `instruction.md`: task specification and deliverables
- `environment/`: starter application, sample inputs and reproducible container
- `tests/`: evaluation and fixture-generation logic
- `solution/`: reference implementation and installation script
- `task.toml`: Harbor-compatible task configuration

## Technical review notes
See `instruction.md` for the exact input/output contract, resource limits, and implementation restrictions.
The reference solution and evaluation tests are provided for buyer-side technical assessment.
The tests may include expected outputs and fixture fingerprints and should not be placed in the solver-facing environment.
These samples have not been independently rerun in the packaging step; inspect and execute
within your own controlled Harbor/Docker environment before drawing conclusions about runtime performance.

## Rights and evaluation
Shared as a confidential technical sample for evaluation purposes, subject to the
applicable NDA and any separately agreed usage terms. Authorship, ownership, prior
distribution and licensing status must be confirmed separately before commercial use.
This README does not grant a copyright license.
