import {
  CreateFactoryDiagnosticBody,
  CreateFactoryDiagnosticResponse,
  CreateFactoryPatternBody,
  CreateFactoryPatternResponse,
  ExportFactoryCandidatesBody,
  GetFactoryOverviewResponse,
  GetFactorySettingsResponse,
  ListFactoryDiagnosticsResponse,
  ListFactoryPatternsResponse,
  ListFactoryRepositoriesResponse,
  ListFactoryTasksQueryParams,
  ListFactoryTasksResponse,
  ReviewFactoryTaskBody,
  ReviewFactoryTaskParams,
  ReviewFactoryTaskResponse,
  ScanFactoryRepositoriesResponse,
  UpdateFactorySettingsBody,
  UpdateFactorySettingsResponse,
} from "@workspace/api-zod";
import {
  db,
  factoryDiagnosticsTable,
  factoryPatternsTable,
  factoryRepositoriesTable,
  factorySettingsTable,
  factoryTasksTable,
} from "@workspace/db";
import { count, desc, eq, inArray } from "drizzle-orm";
import { Router, type IRouter } from "express";
import { createFactoryArchive } from "../lib/factory-archive";
import {
  discoverApprovedRepositories,
  scanRepository,
} from "../lib/factory-miner";

const router: IRouter = Router();

router.use((_req, res, next) => {
  if (process.env.NODE_ENV === "production") {
    res.status(503).json({
      error:
        "The benchmark factory is disabled in production until authentication and authorization are configured.",
    });
    return;
  }
  next();
});

type FactoryTaskRow = typeof factoryTasksTable.$inferSelect;
type FactoryRepositoryRow = typeof factoryRepositoriesTable.$inferSelect;
type FactoryDiagnosticRow = typeof factoryDiagnosticsTable.$inferSelect;
type FactoryPatternRow = typeof factoryPatternsTable.$inferSelect;

function toIso(value: Date | null): string | null {
  return value?.toISOString() ?? null;
}

function taskResponse(
  task: FactoryTaskRow,
  repositoryName: string,
): Record<string, unknown> {
  return {
    id: task.id,
    repositoryId: task.repositoryId,
    repositoryName,
    title: task.title,
    baseCommit: task.baseCommit,
    fixCommit: task.fixCommit,
    changedLines: task.changedLines,
    codeFileCount: task.codeFileCount,
    testFilesChanged: task.testFilesChanged,
    status: task.status,
    createdAt: task.createdAt.toISOString(),
    reviewedAt: toIso(task.reviewedAt),
    reviewNote: task.reviewNote,
  };
}

function diagnosticResponse(row: FactoryDiagnosticRow): Record<string, unknown> {
  return {
    id: row.id,
    taskId: row.taskId,
    category: row.category,
    summary: row.summary,
    createdAt: row.createdAt.toISOString(),
  };
}

function patternResponse(row: FactoryPatternRow): Record<string, unknown> {
  return {
    id: row.id,
    category: row.category,
    description: row.description,
    preventionRule: row.preventionRule,
    timesApplied: row.timesApplied,
    createdAt: row.createdAt.toISOString(),
  };
}

async function getOrCreateSettings() {
  await db
    .insert(factorySettingsTable)
    .values({ id: "factory", targetBatchSize: 12 })
    .onConflictDoNothing();
  const [settings] = await db
    .select()
    .from(factorySettingsTable)
    .where(eq(factorySettingsTable.id, "factory"))
    .limit(1);
  if (!settings) throw new Error("Unable to load benchmark factory settings.");
  return settings;
}

async function getTaskRows(status?: string, limit = 100) {
  const query = db
    .select({
      task: factoryTasksTable,
      repositoryName: factoryRepositoriesTable.name,
      relativePath: factoryRepositoriesTable.relativePath,
    })
    .from(factoryTasksTable)
    .innerJoin(
      factoryRepositoriesTable,
      eq(factoryTasksTable.repositoryId, factoryRepositoriesTable.id),
    )
    .orderBy(desc(factoryTasksTable.createdAt))
    .limit(limit);
  return status ? query.where(eq(factoryTasksTable.status, status)) : query;
}

router.get("/factory/overview", async (_req, res): Promise<void> => {
  const [discovery, diagnosticTotal, patternTotal, groupedTasks, settings] =
    await Promise.all([
      discoverApprovedRepositories(),
      db.select({ value: count() }).from(factoryDiagnosticsTable),
      db.select({ value: count() }).from(factoryPatternsTable),
      db
        .select({ status: factoryTasksTable.status, value: count() })
        .from(factoryTasksTable)
        .groupBy(factoryTasksTable.status),
      getOrCreateSettings(),
    ]);
  const totals = new Map(groupedTasks.map((row) => [row.status, row.value]));
  const recentRows = await getTaskRows(undefined, 8);
  const response = GetFactoryOverviewResponse.parse({
    repositoryCount: discovery.repositories.length,
    taskCount: groupedTasks.reduce((sum, row) => sum + row.value, 0),
    needsReviewCount: totals.get("needs_review") ?? 0,
    acceptedCount: totals.get("accepted") ?? 0,
    rejectedCount: totals.get("rejected") ?? 0,
    diagnosticCount: diagnosticTotal[0]?.value ?? 0,
    patternCount: patternTotal[0]?.value ?? 0,
    lastScanAt: toIso(settings.lastScanAt),
    recentTasks: recentRows.map((row) => taskResponse(row.task, row.repositoryName)),
  });
  res.json(response);
});

router.get("/factory/settings", async (_req, res): Promise<void> => {
  const [settings, discovery] = await Promise.all([
    getOrCreateSettings(),
    discoverApprovedRepositories(),
  ]);
  res.json(
    GetFactorySettingsResponse.parse({
      targetBatchSize: settings.targetBatchSize,
      approvedRootConfigured: discovery.root !== null,
      repositoryCount: discovery.repositories.length,
      lastScanAt: toIso(settings.lastScanAt),
    }),
  );
});

router.put("/factory/settings", async (req, res): Promise<void> => {
  const parsed = UpdateFactorySettingsBody.safeParse(req.body);
  if (!parsed.success) {
    res.status(400).json({ error: parsed.error.message });
    return;
  }

  await getOrCreateSettings();
  const [settings] = await db
    .update(factorySettingsTable)
    .set({ targetBatchSize: parsed.data.targetBatchSize })
    .where(eq(factorySettingsTable.id, "factory"))
    .returning();
  if (!settings) {
    res.status(500).json({ error: "Unable to save settings." });
    return;
  }
  const discovery = await discoverApprovedRepositories();
  res.json(
    UpdateFactorySettingsResponse.parse({
      targetBatchSize: settings.targetBatchSize,
      approvedRootConfigured: discovery.root !== null,
      repositoryCount: discovery.repositories.length,
      lastScanAt: toIso(settings.lastScanAt),
    }),
  );
});

router.get("/factory/repositories", async (_req, res): Promise<void> => {
  const discovery = await discoverApprovedRepositories();
  const scannedRows = await db
    .select()
    .from(factoryRepositoriesTable)
    .orderBy(factoryRepositoriesTable.name);
  const scannedByPath = new Map<string, FactoryRepositoryRow>();
  for (const row of scannedRows) scannedByPath.set(row.relativePath, row);
  res.json(
    ListFactoryRepositoriesResponse.parse(
      discovery.repositories.map((repository) => {
        const previous = scannedByPath.get(repository.relativePath);
        return {
          id: previous?.id ?? `unscanned-${repository.relativePath}`,
          name: repository.name,
          relativePath: repository.relativePath,
          branch: repository.branch,
          lastScannedAt: toIso(previous?.lastScannedAt ?? null),
        };
      }),
    ),
  );
});

router.post("/factory/scan", async (req, res): Promise<void> => {
  const discovery = await discoverApprovedRepositories();
  if (!discovery.root) {
    res.status(400).json({
      error: "Set BENCHMARK_REPO_ROOT to the explicitly approved repository root.",
    });
    return;
  }

  const settings = await getOrCreateSettings();
  let commitsInspected = 0;
  let candidatesAdded = 0;
  let candidatesAlreadyKnown = 0;
  let scannedRepositories = 0;
  const completedAt = new Date();

  for (const repository of discovery.repositories) {
    try {
      const result = await scanRepository(discovery.root, repository);
      const [storedRepository] = await db
        .insert(factoryRepositoriesTable)
        .values({
          name: repository.name,
          relativePath: repository.relativePath,
          branch: repository.branch,
          lastScannedAt: completedAt,
        })
        .onConflictDoUpdate({
          target: factoryRepositoriesTable.relativePath,
          set: {
            name: repository.name,
            branch: repository.branch,
            lastScannedAt: completedAt,
          },
        })
        .returning();
      if (!storedRepository) continue;

      scannedRepositories += 1;
      commitsInspected += result.commitsInspected;
      for (const candidate of result.candidates) {
        if (candidatesAdded >= settings.targetBatchSize) break;
        const inserted = await db
          .insert(factoryTasksTable)
          .values({
            repositoryId: storedRepository.id,
            title: candidate.title,
            baseCommit: candidate.baseCommit,
            fixCommit: candidate.fixCommit,
            changedLines: candidate.changedLines,
            codeFileCount: candidate.codeFileCount,
            testFilesChanged: candidate.testFilesChanged,
          })
          .onConflictDoNothing()
          .returning({ id: factoryTasksTable.id });
        if (inserted.length > 0) candidatesAdded += 1;
        else candidatesAlreadyKnown += 1;
      }
    } catch (error) {
      req.log.warn(
        {
          relativePath: repository.relativePath,
          error: error instanceof Error ? error.message : "Unknown error",
        },
        "Skipping repository during read-only benchmark scan",
      );
    }
  }

  await db
    .update(factorySettingsTable)
    .set({ lastScanAt: completedAt })
    .where(eq(factorySettingsTable.id, "factory"));

  res.json(
    ScanFactoryRepositoriesResponse.parse({
      scannedRepositories,
      commitsInspected,
      candidatesAdded,
      candidatesAlreadyKnown,
      completedAt: completedAt.toISOString(),
    }),
  );
});

router.get("/factory/tasks", async (req, res): Promise<void> => {
  const parsed = ListFactoryTasksQueryParams.safeParse(req.query);
  if (!parsed.success) {
    res.status(400).json({ error: parsed.error.message });
    return;
  }
  const rows = await getTaskRows(parsed.data.status);
  res.json(
    ListFactoryTasksResponse.parse(
      rows.map((row) => taskResponse(row.task, row.repositoryName)),
    ),
  );
});

router.patch("/factory/tasks/:taskId/review", async (req, res): Promise<void> => {
  const params = ReviewFactoryTaskParams.safeParse(req.params);
  if (!params.success) {
    res.status(400).json({ error: params.error.message });
    return;
  }
  const body = ReviewFactoryTaskBody.safeParse(req.body);
  if (!body.success) {
    res.status(400).json({ error: body.error.message });
    return;
  }
  const [task] = await db
    .update(factoryTasksTable)
    .set({
      status: body.data.status,
      reviewNote: body.data.reviewNote?.trim() || null,
      reviewedAt: new Date(),
    })
    .where(eq(factoryTasksTable.id, params.data.taskId))
    .returning();
  if (!task) {
    res.status(404).json({ error: "Candidate not found." });
    return;
  }
  const [repository] = await db
    .select({ name: factoryRepositoriesTable.name })
    .from(factoryRepositoriesTable)
    .where(eq(factoryRepositoriesTable.id, task.repositoryId))
    .limit(1);
  if (!repository) {
    res.status(404).json({ error: "Candidate repository not found." });
    return;
  }
  res.json(ReviewFactoryTaskResponse.parse(taskResponse(task, repository.name)));
});

router.get("/factory/diagnostics", async (_req, res): Promise<void> => {
  const rows = await db
    .select()
    .from(factoryDiagnosticsTable)
    .orderBy(desc(factoryDiagnosticsTable.createdAt))
    .limit(100);
  res.json(
    ListFactoryDiagnosticsResponse.parse(rows.map((row) => diagnosticResponse(row))),
  );
});

router.post("/factory/diagnostics", async (req, res): Promise<void> => {
  const parsed = CreateFactoryDiagnosticBody.safeParse(req.body);
  if (!parsed.success) {
    res.status(400).json({ error: parsed.error.message });
    return;
  }
  const [task] = await db
    .select({ id: factoryTasksTable.id })
    .from(factoryTasksTable)
    .where(eq(factoryTasksTable.id, parsed.data.taskId))
    .limit(1);
  if (!task) {
    res.status(404).json({ error: "Candidate not found." });
    return;
  }
  const [row] = await db
    .insert(factoryDiagnosticsTable)
    .values(parsed.data)
    .returning();
  if (!row) {
    res.status(500).json({ error: "Unable to save review finding." });
    return;
  }
  res.status(201).json(CreateFactoryDiagnosticResponse.parse(diagnosticResponse(row)));
});

router.get("/factory/patterns", async (_req, res): Promise<void> => {
  const rows = await db
    .select()
    .from(factoryPatternsTable)
    .orderBy(desc(factoryPatternsTable.createdAt))
    .limit(100);
  res.json(ListFactoryPatternsResponse.parse(rows.map((row) => patternResponse(row))));
});

router.post("/factory/patterns", async (req, res): Promise<void> => {
  const parsed = CreateFactoryPatternBody.safeParse(req.body);
  if (!parsed.success) {
    res.status(400).json({ error: parsed.error.message });
    return;
  }
  const [row] = await db
    .insert(factoryPatternsTable)
    .values(parsed.data)
    .returning();
  if (!row) {
    res.status(500).json({ error: "Unable to save guidance pattern." });
    return;
  }
  res.status(201).json(CreateFactoryPatternResponse.parse(patternResponse(row)));
});

router.post("/factory/export", async (req, res): Promise<void> => {
  const parsed = ExportFactoryCandidatesBody.safeParse(req.body);
  if (!parsed.success) {
    res.status(400).json({ error: parsed.error.message });
    return;
  }
  const uniqueIds = [...new Set(parsed.data.taskIds)];
  if (uniqueIds.length !== parsed.data.taskIds.length) {
    res.status(400).json({ error: "Select each candidate only once." });
    return;
  }

  const rows = await db
    .select({
      task: factoryTasksTable,
      repositoryName: factoryRepositoriesTable.name,
      relativePath: factoryRepositoriesTable.relativePath,
    })
    .from(factoryTasksTable)
    .innerJoin(
      factoryRepositoriesTable,
      eq(factoryTasksTable.repositoryId, factoryRepositoriesTable.id),
    )
    .where(inArray(factoryTasksTable.id, uniqueIds));
  if (
    rows.length !== uniqueIds.length ||
    rows.some((row) => row.task.status !== "accepted")
  ) {
    res.status(400).json({
      error: "Only existing, operator-accepted candidates can be exported.",
    });
    return;
  }

  const diagnostics = await db
    .select()
    .from(factoryDiagnosticsTable)
    .where(inArray(factoryDiagnosticsTable.taskId, uniqueIds))
    .orderBy(desc(factoryDiagnosticsTable.createdAt));
  const archive = createFactoryArchive([
    {
      name: "README.md",
      content:
        "# Reviewed benchmark candidates\n\nThis is a metadata-only review bundle. It contains commit references and operator-entered review notes. It does not contain repository source, tests, execution scripts, model trajectories, or automated verification. Acceptance records human review only; it is not a verified or difficulty-rated benchmark.\n",
    },
    {
      name: "candidates.json",
      content: JSON.stringify(
        rows.map(({ task, repositoryName, relativePath }) => ({
          ...taskResponse(task, repositoryName),
          relativePath,
        })),
        null,
        2,
      ),
    },
    {
      name: "review-findings.json",
      content: JSON.stringify(
        diagnostics.map((row) => diagnosticResponse(row)),
        null,
        2,
      ),
    },
  ]);
  res
    .status(200)
    .type("application/gzip")
    .attachment("reviewed-candidates.tar.gz")
    .send(archive);
});

export default router;
