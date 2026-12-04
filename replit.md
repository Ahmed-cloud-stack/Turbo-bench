# Benchmark Factory

An operator-controlled lab for discovering substantive commits in explicitly approved local Git repositories and tracking human review findings.

## Run & Operate

- `pnpm --filter @workspace/api-server run dev` — run the API server (port 5000)
- `pnpm --filter @workspace/benchmark-factory run dev` — run the dashboard
- `pnpm run typecheck` — full typecheck across all packages
- `pnpm run build` — typecheck + build all packages
- `pnpm --filter @workspace/api-spec run codegen` — regenerate API hooks and Zod schemas from the OpenAPI spec
- `pnpm --filter @workspace/db run push` — push DB schema changes (dev only)
- Required env: `DATABASE_URL` — Postgres connection string
- Optional env: `BENCHMARK_REPO_ROOT` — the explicitly approved directory containing Git repositories. The scanner checks only that directory and its direct child directories.

## Stack

- pnpm workspaces, Node.js 24, TypeScript 5.9
- API: Express 5
- DB: PostgreSQL + Drizzle ORM
- Validation: Zod (`zod/v4`), `drizzle-zod`
- API codegen: Orval (from OpenAPI spec)
- Build: esbuild (CJS bundle)

## Where things live

- `artifacts/benchmark-factory/` — operator dashboard
- `artifacts/api-server/src/routes/factory.ts` — benchmark factory API
- `artifacts/api-server/src/lib/factory-miner.ts` — bounded, read-only Git history scanner
- `artifacts/api-server/src/lib/factory-archive.ts` — metadata-only gzip tar export
- `lib/api-spec/openapi.yaml` — source of truth for API contracts
- `lib/db/src/schema/factory.ts` — persisted candidates, manual review findings, patterns, and settings

## Architecture decisions

- Scans are initiated by an operator; there is no 24/7 worker or unattended agent execution.
- The scanner never checks out commits, runs repository code or tests, writes to repositories, or contacts remotes.
- Exports contain commit references and operator-entered notes only; they are not executable Harbor tasks and do not claim automated verification or difficulty ratings.
- Repository discovery is limited to the configured root and direct child repositories with a `.git` directory; repository paths are not accepted from browser requests.

## Product

- Review substantive local commit candidates, record acceptance decisions, maintain manual diagnostics and reusable review guidance, and export accepted metadata bundles.
- Model execution, automatic learning, source-code packaging, and unattended repository operations are out of scope.

## User preferences

Keep this project limited to an operator-controlled, isolated benchmark review workflow.

## Gotchas

- Keep the repository root unset until the operator has explicitly selected an approved directory.
- Do not publish this dashboard until authentication and authorization are added; the current API does not enforce user identity.

## Pointers

- See the `pnpm-workspace` skill for workspace structure, TypeScript setup, and package details
