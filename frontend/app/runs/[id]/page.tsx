import Link from "next/link";
import { notFound } from "next/navigation";
import { StatusBadge } from "@/components/badges";
import { ExplanationPanel } from "@/components/explanation";
import { Payload, Timeline } from "@/components/timeline";
import { getRun } from "@/lib/api";
import { cost, dateTime, duration, pretty } from "@/lib/format";

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const run = await getRun(id);
  if (!run) notFound();

  const facts = [
    ["Started", dateTime(run.started_at)],
    ["Steps", String(run.step_count)],
    ["Tokens", run.total_tokens.toLocaleString("en")],
    ["Cost", cost(run.total_cost_usd)],
    ["Step time", duration(run.total_duration_ms)],
  ];

  return (
    <div>
      <Link href="/" className="text-sm text-zinc-500 hover:underline">← All runs</Link>
      <div className="mt-2 flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold">{run.name}</h1>
        <StatusBadge status={run.status} />
        <span className="font-mono text-xs text-zinc-500">{run.project} · {run.id}</span>
      </div>
      <dl className="mt-4 flex flex-wrap gap-x-8 gap-y-2 text-sm">
        {facts.map(([label, value]) => (
          <div key={label}>
            <dt className="text-xs text-zinc-500">{label}</dt>
            <dd className="tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
      {run.error && <Payload title="Run error" tone="error">{run.error}</Payload>}
      <div className="grid gap-x-4 sm:grid-cols-2">
        <Payload title="Run input">{pretty(run.input)}</Payload>
        <Payload title="Run output">{pretty(run.output)}</Payload>
      </div>
      {run.status !== "running" && <ExplanationPanel run={run} />}
      <h2 className="mt-8 mb-3 text-sm font-semibold uppercase tracking-wide text-zinc-500">Timeline</h2>
      <Timeline run={run} />
    </div>
  );
}
