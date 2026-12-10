"use client";

import Link from "next/link";
import { useState } from "react";
import type { RunSummary } from "@/lib/api";
import { cost, dateTime, duration } from "@/lib/format";
import { StatusBadge } from "./badges";

export function RunTable({ runs }: { runs: RunSummary[] }) {
  const [picked, setPicked] = useState<string[]>([]);

  function toggle(id: string) {
    setPicked((current) =>
      current.includes(id) ? current.filter((x) => x !== id) : [...current, id].slice(-2),
    );
  }

  return (
    <div>
      <div className="mb-3 flex h-8 items-center justify-between text-sm text-zinc-500">
        <span>Tick two runs to compare them.</span>
        {picked.length === 2 && (
          <Link
            href={`/diff?a=${picked[0]}&b=${picked[1]}`}
            className="rounded-md bg-foreground px-3 py-1.5 text-sm font-medium text-background"
          >
            Compare selected
          </Link>
        )}
      </div>
      <div className="overflow-x-auto rounded-lg border border-line">
        <table className="w-full text-sm">
          <thead className="bg-panel text-left text-xs uppercase tracking-wide text-zinc-500">
            <tr>
              <th className="w-8 px-3 py-2" />
              <th className="px-3 py-2">Run</th>
              <th className="px-3 py-2">Status</th>
              <th className="px-3 py-2">Started</th>
              <th className="px-3 py-2 text-right">Steps</th>
              <th className="px-3 py-2 text-right">Tokens</th>
              <th className="px-3 py-2 text-right">Cost</th>
              <th className="px-3 py-2 text-right">Time</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((run) => (
              <tr key={run.id} className="border-t border-line hover:bg-panel">
                <td className="px-3 py-2">
                  <input
                    type="checkbox"
                    aria-label={`Select run ${run.name}`}
                    checked={picked.includes(run.id)}
                    onChange={() => toggle(run.id)}
                  />
                </td>
                <td className="px-3 py-2">
                  <Link href={`/runs/${run.id}`} className="font-medium hover:underline">
                    {run.name}
                  </Link>
                  <div className="font-mono text-xs text-zinc-500">
                    {run.project} · {run.id.slice(0, 8)}
                    {run.agent && ` · ${run.agent}`}
                    {run.child_count > 0 &&
                      ` · ${run.child_count} sub-agent ${run.child_count === 1 ? "run" : "runs"}`}
                  </div>
                  {run.error && (
                    <div className="mt-0.5 max-w-md truncate text-xs text-red-600 dark:text-red-400">
                      {run.error}
                    </div>
                  )}
                </td>
                <td className="px-3 py-2"><StatusBadge status={run.status} /></td>
                <td className="px-3 py-2 whitespace-nowrap text-zinc-500">{dateTime(run.started_at)}</td>
                <td className="px-3 py-2 text-right tabular-nums">{run.step_count}</td>
                <td className="px-3 py-2 text-right tabular-nums">{run.total_tokens.toLocaleString("en")}</td>
                <td className="px-3 py-2 text-right tabular-nums">{cost(run.total_cost_usd)}</td>
                <td className="px-3 py-2 text-right tabular-nums">{duration(run.total_duration_ms)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
