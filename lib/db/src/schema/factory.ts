import {
  boolean,
  integer,
  pgTable,
  text,
  timestamp,
  unique,
  uuid,
} from "drizzle-orm/pg-core";

export const factorySettingsTable = pgTable("benchmark_factory_settings", {
  id: text("id").primaryKey(),
  targetBatchSize: integer("target_batch_size").notNull().default(12),
  lastScanAt: timestamp("last_scan_at", { withTimezone: true }),
});

export const factoryRepositoriesTable = pgTable(
  "benchmark_factory_repositories",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    name: text("name").notNull(),
    relativePath: text("relative_path").notNull(),
    branch: text("branch"),
    lastScannedAt: timestamp("last_scanned_at", { withTimezone: true }),
  },
  (table) => [unique("benchmark_factory_repositories_path_unique").on(table.relativePath)],
);

export const factoryTasksTable = pgTable(
  "benchmark_factory_tasks",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    repositoryId: uuid("repository_id")
      .notNull()
      .references(() => factoryRepositoriesTable.id, { onDelete: "cascade" }),
    title: text("title").notNull(),
    baseCommit: text("base_commit").notNull(),
    fixCommit: text("fix_commit").notNull(),
    changedLines: integer("changed_lines").notNull(),
    codeFileCount: integer("code_file_count").notNull(),
    testFilesChanged: boolean("test_files_changed").notNull(),
    status: text("status").notNull().default("needs_review"),
    createdAt: timestamp("created_at", { withTimezone: true })
      .notNull()
      .defaultNow(),
    reviewedAt: timestamp("reviewed_at", { withTimezone: true }),
    reviewNote: text("review_note"),
  },
  (table) => [
    unique("benchmark_factory_tasks_commit_unique").on(
      table.repositoryId,
      table.fixCommit,
    ),
  ],
);

export const factoryDiagnosticsTable = pgTable("benchmark_factory_diagnostics", {
  id: uuid("id").primaryKey().defaultRandom(),
  taskId: uuid("task_id")
    .notNull()
    .references(() => factoryTasksTable.id, { onDelete: "cascade" }),
  category: text("category").notNull(),
  summary: text("summary").notNull(),
  createdAt: timestamp("created_at", { withTimezone: true })
    .notNull()
    .defaultNow(),
});

export const factoryPatternsTable = pgTable("benchmark_factory_patterns", {
  id: uuid("id").primaryKey().defaultRandom(),
  category: text("category").notNull(),
  description: text("description").notNull(),
  preventionRule: text("prevention_rule").notNull(),
  timesApplied: integer("times_applied").notNull().default(0),
  createdAt: timestamp("created_at", { withTimezone: true })
    .notNull()
    .defaultNow(),
});

export type FactorySettings = typeof factorySettingsTable.$inferSelect;
export type FactoryRepository = typeof factoryRepositoriesTable.$inferSelect;
export type FactoryTask = typeof factoryTasksTable.$inferSelect;
export type FactoryDiagnostic = typeof factoryDiagnosticsTable.$inferSelect;
export type FactoryPattern = typeof factoryPatternsTable.$inferSelect;
