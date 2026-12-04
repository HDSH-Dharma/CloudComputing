import { readFileSync } from "node:fs";
import { PGlite } from "@electric-sql/pglite";
import { beforeAll, describe, expect, it } from "vitest";

// Runs the real schema and ledger migrations on an in-memory Postgres, so these tests break when the SQL rule changes.
const migration = (f: string) => readFileSync(new URL(`../supabase/migrations/${f}`, import.meta.url), "utf8");
const U = "00000000-0000-0000-0000-00000000000a";
const db = new PGlite();

/** A spool with `remainingNetG` left (tare 200 g) and a printing job on it; returns the job id. */
async function jobOnSpool(remainingNetG: number, estimateG: number | null = null) {
  const spool = (await db.query<{ id: string }>(
    `insert into public.spools (owner_id, initial_net_weight_g, remaining_weight_g, tare_weight_g) values ($1, 1000, $2, 200) returning id`,
    [U, remainingNetG])).rows[0]!.id;
  return (await db.query<{ id: string }>(
    `insert into public.print_jobs (owner_id, name, spool_id, status, est_filament_g) values ($1, 'test', $2, 'printing', $3) returning id`,
    [U, spool, estimateG])).rows[0]!.id;
}
const finish = (job: string, grossAfterG: number) =>
  db.query<{ actual_filament_g: string; discrepancy_g: string; discrepancy_pct: string; status: string }>(
    `select actual_filament_g, discrepancy_g, discrepancy_pct, status from public.finish_print_job($1, $2)`, [job, grossAfterG]);

beforeAll(async () => {
  await db.exec(`
    create role anon nologin; create role authenticated nologin; create role service_role nologin;
    create schema auth;
    create table auth.users (id uuid primary key, email text, raw_user_meta_data jsonb default '{}');
    create function auth.uid() returns uuid language sql stable as $$ select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$;
  `);
  await db.exec(migration("20261112000001_core_schema.sql"));
  await db.exec(migration("20261112000003_ledger_functions_and_views.sql"));
  await db.query(`insert into auth.users (id, email) values ($1, 'a@example.com')`, [U]);
}, 30_000);

describe("finish_print_job (SQL)", () => {
  it("computes actual usage, discrepancy vs estimate, and updates the spool", async () => {
    const job = await jobOnSpool(650, 11.69);
    const row = (await finish(job, 836.8)).rows[0]!; // 836.8 gross - 200 tare = 636.8 net left
    expect(Number(row.actual_filament_g)).toBe(13.2);
    expect(Number(row.discrepancy_g)).toBe(1.51);
    expect(Number(row.discrepancy_pct)).toBe(12.92);
    expect(row.status).toBe("completed");
    const left = (await db.query<{ g: string }>(`select remaining_weight_g g from public.spools s join public.print_jobs j on j.spool_id = s.id where j.id = $1`, [job])).rows[0]!.g;
    expect(Number(left)).toBe(636.8);
  });

  it("clamps scale noise within the 2 g tolerance to zero", async () => {
    const job = await jobOnSpool(500);
    expect(Number((await finish(job, 701)).rows[0]!.actual_filament_g)).toBe(0);
  });

  it("rejects a spool that got clearly heavier, and a second finish of the same job", async () => {
    await expect(finish(await jobOnSpool(500), 720)).rejects.toThrow(/heavier/);
    const job = await jobOnSpool(500);
    await finish(job, 690);
    await expect(finish(job, 680)).rejects.toThrow(/already has an actual weight/);
  });
});
