import { randomUUID } from "node:crypto";
import { getTableName, type Table } from "drizzle-orm";
import { drizzle } from "drizzle-orm/node-postgres";
import pg from "pg";
import * as schema from "./schema";

const { Pool } = pg;

type DbType = ReturnType<typeof drizzle<typeof schema>>;
type RowRecord = Record<string, unknown>;

function toCamelCase(name: string): string {
  return name.replace(/_([a-z])/g, (_, letter: string) => letter.toUpperCase());
}

function getColumnKey(chunk: unknown): string | null {
  if (!chunk || typeof chunk !== "object") return null;
  const candidate = chunk as { name?: unknown; columnType?: unknown };
  if (typeof candidate.name === "string" && candidate.columnType) {
    return toCamelCase(candidate.name);
  }
  return null;
}

function extractPredicate(whereClause: unknown): (row: RowRecord) => boolean {
  if (!whereClause || typeof whereClause !== "object") {
    return () => true;
  }

  const chunks = (whereClause as { queryChunks?: unknown[] }).queryChunks;
  if (!Array.isArray(chunks)) {
    return () => true;
  }

  let colKey: string | null = null;
  const values: unknown[] = [];
  let isInClause = false;

  for (const chunk of chunks) {
    if (!colKey) {
      colKey = getColumnKey(chunk);
    }
    if (chunk && typeof chunk === "object" && "value" in chunk) {
      const paramVal = (chunk as { value: unknown }).value;
      if (Array.isArray(paramVal)) {
        isInClause = true;
        values.push(...paramVal);
      } else {
        values.push(paramVal);
      }
    } else if (
      chunk &&
      typeof chunk === "object" &&
      "value" in chunk === false &&
      Array.isArray((chunk as { value?: unknown[] }).value)
    ) {
      isInClause = true;
    }
    if (
      chunk &&
      typeof chunk === "object" &&
      Array.isArray((chunk as { value?: unknown }).value)
    ) {
      isInClause = true;
    }
    const strChunks = (chunk as { value?: unknown }).value;
    if (Array.isArray(strChunks) && strChunks.some((s) => typeof s === "string" && s.toLowerCase().includes(" in "))) {
      isInClause = true;
    }
  }

  // Also handle nested Param chunks in drizzle-orm SQL (e.g. inArray wraps each element or passes array)
  if (!colKey) {
    return () => true;
  }

  if (isInClause || values.length > 1) {
    const allowed = new Set(values);
    return (row) => allowed.has(row[colKey!]);
  }

  if (values.length === 1) {
    const expected = values[0];
    return (row) => row[colKey!] === expected;
  }

  return () => true;
}

function isTableObject(val: unknown): val is Table {
  if (!val || typeof val !== "object") return false;
  try {
    return Boolean(getTableName(val as Table));
  } catch {
    return false;
  }
}

function createInMemoryDb(): DbType {
  const tables = new Map<string, RowRecord[]>();

  const getRows = (table: Table): RowRecord[] => {
    const name = getTableName(table);
    let rows = tables.get(name);
    if (!rows) {
      rows = [];
      tables.set(name, rows);
    }
    return rows;
  };

  const applyDefaults = (tableName: string, values: RowRecord): RowRecord => {
    const now = new Date();
    const row: RowRecord = { ...values };
    if (tableName === "benchmark_factory_settings") {
      if (row.targetBatchSize === undefined) row.targetBatchSize = 12;
      if (row.lastScanAt === undefined) row.lastScanAt = null;
    } else if (tableName === "benchmark_factory_repositories") {
      if (!row.id) row.id = randomUUID();
      if (row.branch === undefined) row.branch = null;
      if (row.lastScannedAt === undefined) row.lastScannedAt = null;
    } else if (tableName === "benchmark_factory_tasks") {
      if (!row.id) row.id = randomUUID();
      if (!row.status) row.status = "needs_review";
      if (!row.createdAt) row.createdAt = now;
      if (row.reviewedAt === undefined) row.reviewedAt = null;
      if (row.reviewNote === undefined) row.reviewNote = null;
    } else if (tableName === "benchmark_factory_diagnostics") {
      if (!row.id) row.id = randomUUID();
      if (!row.createdAt) row.createdAt = now;
    } else if (tableName === "benchmark_factory_patterns") {
      if (!row.id) row.id = randomUUID();
      if (row.timesApplied === undefined) row.timesApplied = 0;
      if (!row.createdAt) row.createdAt = now;
    }
    return row;
  };

  const findConflictIndex = (
    tableName: string,
    rows: RowRecord[],
    candidate: RowRecord,
  ): number => {
    if (tableName === "benchmark_factory_settings") {
      return rows.findIndex((r) => r.id === candidate.id);
    }
    if (tableName === "benchmark_factory_repositories") {
      return rows.findIndex((r) => r.relativePath === candidate.relativePath);
    }
    if (tableName === "benchmark_factory_tasks") {
      return rows.findIndex(
        (r) =>
          r.repositoryId === candidate.repositoryId &&
          r.fixCommit === candidate.fixCommit,
      );
    }
    return candidate.id ? rows.findIndex((r) => r.id === candidate.id) : -1;
  };

  const makeSelectBuilder = (selection?: Record<string, unknown>) => {
    let mainTable: Table | null = null;
    let joinedTable: Table | null = null;
    let predicate: (row: RowRecord) => boolean = () => true;
    let limitCount: number | null = null;
    let groupColKey: string | null = null;

    const execute = async (): Promise<unknown[]> => {
      if (!mainTable) return [];
      const tableName = getTableName(mainTable);
      const baseRows = getRows(mainTable);

      if (joinedTable) {
        const repoRows = getRows(joinedTable);
        const repoById = new Map(repoRows.map((r) => [r.id, r]));
        let joined = baseRows
          .filter(predicate)
          .map((row) => {
            const repo = repoById.get(row.repositoryId);
            if (!repo) return null;
            if (!selection) return { ...row };
            const out: RowRecord = {};
            for (const [key, spec] of Object.entries(selection)) {
              if (isTableObject(spec)) {
                out[key] = row;
              } else {
                const colKey = getColumnKey(spec);
                out[key] = colKey ? (repo[colKey] ?? row[colKey]) : undefined;
              }
            }
            return out;
          })
          .filter((item): item is RowRecord => item !== null);

        joined.sort((a, b) => {
          const aTime = (a.task as RowRecord | undefined)?.createdAt ?? a.createdAt;
          const bTime = (b.task as RowRecord | undefined)?.createdAt ?? b.createdAt;
          const aMs = aTime instanceof Date ? aTime.getTime() : 0;
          const bMs = bTime instanceof Date ? bTime.getTime() : 0;
          return bMs - aMs;
        });

        if (limitCount !== null) {
          joined = joined.slice(0, limitCount);
        }
        return joined;
      }

      const filtered = baseRows.filter(predicate);

      if (groupColKey) {
        const counts = new Map<unknown, number>();
        for (const row of filtered) {
          const k = row[groupColKey];
          counts.set(k, (counts.get(k) ?? 0) + 1);
        }
        return Array.from(counts.entries()).map(([groupVal, value]) => ({
          [groupColKey!]: groupVal,
          value,
        }));
      }

      if (selection) {
        const keys = Object.keys(selection);
        if (keys.length === 1 && keys[0] === "value") {
          return [{ value: filtered.length }];
        }
        const projected = filtered.map((row) => {
          const out: RowRecord = {};
          for (const [k, spec] of Object.entries(selection)) {
            const colKey = getColumnKey(spec);
            out[k] = colKey ? row[colKey] : row[k];
          }
          return out;
        });
        return limitCount !== null ? projected.slice(0, limitCount) : projected;
      }

      const sorted = [...filtered].sort((a, b) => {
        if (a.createdAt instanceof Date && b.createdAt instanceof Date) {
          return b.createdAt.getTime() - a.createdAt.getTime();
        }
        if (tableName === "benchmark_factory_repositories") {
          return String(a.name ?? "").localeCompare(String(b.name ?? ""));
        }
        return 0;
      });
      return limitCount !== null ? sorted.slice(0, limitCount) : sorted;
    };

    const builder: Record<string, unknown> = {
      from(table: Table) {
        mainTable = table;
        return builder;
      },
      innerJoin(table: Table) {
        joinedTable = table;
        return builder;
      },
      where(clause: unknown) {
        predicate = extractPredicate(clause);
        return builder;
      },
      orderBy() {
        return builder;
      },
      limit(n: number) {
        limitCount = n;
        return builder;
      },
      groupBy(col: unknown) {
        groupColKey = getColumnKey(col);
        return builder;
      },
      then<TResult1 = unknown[], TResult2 = never>(
        onfulfilled?: ((value: unknown[]) => TResult1 | PromiseLike<TResult1>) | null,
        onrejected?: ((reason: unknown) => TResult2 | PromiseLike<TResult2>) | null,
      ) {
        return execute().then(onfulfilled, onrejected);
      },
    };

    return builder;
  };

  const mock = {
    select(selection?: Record<string, unknown>) {
      return makeSelectBuilder(selection);
    },
    insert(table: Table) {
      const tableName = getTableName(table);
      let pendingValues: RowRecord[] = [];
      let conflictMode: "error" | "nothing" | "update" = "error";
      let updateSet: RowRecord | null = null;
      let returningSpec: Record<string, unknown> | undefined;

      const execute = async (): Promise<RowRecord[]> => {
        const rows = getRows(table);
        const results: RowRecord[] = [];

        for (const item of pendingValues) {
          const row = applyDefaults(tableName, item);
          const idx = findConflictIndex(tableName, rows, row);
          if (idx !== -1) {
            if (conflictMode === "nothing") {
              continue;
            }
            if (conflictMode === "update" && updateSet) {
              const updated = { ...rows[idx], ...updateSet };
              rows[idx] = updated;
              results.push(updated);
              continue;
            }
          }
          rows.push(row);
          results.push(row);
        }

        if (returningSpec) {
          return results.map((r) => {
            const out: RowRecord = {};
            for (const key of Object.keys(returningSpec!)) {
              out[key] = r[key];
            }
            return out;
          });
        }
        return results;
      };

      const builder: Record<string, unknown> = {
        values(val: RowRecord | RowRecord[]) {
          pendingValues = Array.isArray(val) ? val : [val];
          return builder;
        },
        onConflictDoNothing() {
          conflictMode = "nothing";
          return builder;
        },
        onConflictDoUpdate(config: { set: RowRecord }) {
          conflictMode = "update";
          updateSet = config.set;
          return builder;
        },
        returning(spec?: Record<string, unknown>) {
          returningSpec = spec;
          return builder;
        },
        then<TResult1 = RowRecord[], TResult2 = never>(
          onfulfilled?: ((value: RowRecord[]) => TResult1 | PromiseLike<TResult1>) | null,
          onrejected?: ((reason: unknown) => TResult2 | PromiseLike<TResult2>) | null,
        ) {
          return execute().then(onfulfilled, onrejected);
        },
      };
      return builder;
    },
    update(table: Table) {
      let updateSet: RowRecord = {};
      let predicate: (row: RowRecord) => boolean = () => true;

      const execute = async (): Promise<RowRecord[]> => {
        const rows = getRows(table);
        const updated: RowRecord[] = [];
        for (let i = 0; i < rows.length; i += 1) {
          if (predicate(rows[i])) {
            rows[i] = { ...rows[i], ...updateSet };
            updated.push(rows[i]);
          }
        }
        return updated;
      };

      const builder: Record<string, unknown> = {
        set(val: RowRecord) {
          updateSet = val;
          return builder;
        },
        where(clause: unknown) {
          predicate = extractPredicate(clause);
          return builder;
        },
        returning() {
          return builder;
        },
        then<TResult1 = RowRecord[], TResult2 = never>(
          onfulfilled?: ((value: RowRecord[]) => TResult1 | PromiseLike<TResult1>) | null,
          onrejected?: ((reason: unknown) => TResult2 | PromiseLike<TResult2>) | null,
        ) {
          return execute().then(onfulfilled, onrejected);
        },
      };
      return builder;
    },
  };

  return mock as unknown as DbType;
}

let pool: pg.Pool;
let db: DbType;

if (process.env.DATABASE_URL) {
  try {
    pool = new Pool({ connectionString: process.env.DATABASE_URL });
    db = drizzle(pool, { schema });
  } catch {
    console.warn("[AI Studio] Database connection failed — using in-memory mock");
    pool = null as unknown as pg.Pool;
    db = createInMemoryDb();
  }
} else {
  console.warn("[AI Studio] DATABASE_URL not set — using in-memory mock database");
  pool = null as unknown as pg.Pool;
  db = createInMemoryDb();
}

export { pool, db };
export * from "./schema";
