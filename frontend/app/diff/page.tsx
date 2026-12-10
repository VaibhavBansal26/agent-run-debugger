import Link from "next/link";
import { notFound } from "next/navigation";
import { KindBadge, StatusBadge } from "@/components/badges";
import { getDiff, type RunSummary, type Step } from "@/lib/api";
import { duration, pretty } from "@/lib/format";

export default async function Page({
  searchParams,
}: {
  searchParams: Promise<{ a?: string; b?: string }>;
}) {
  const { a, b } = await searchParams;
  if (!a || !b) notFound();
  const diff = await getDiff(a, b);
  if (!diff) notFound();

  return (
    <div>
      <Link href="/" className="text-sm text-zinc-500 hover:underline">← All runs</Link>
      <h1 className="mt-2 text-xl font-semibold">Compare runs</h1>
      <p className="mt-1 text-sm text-zinc-500">
        {diff.first_divergence === null
          ? "These runs are identical step for step."
          : `The runs first diverge at step ${diff.first_divergence}.`}
      </p>
      <div className="mt-4 grid grid-cols-2 gap-4">
        <RunHeader label="A" run={diff.a} />
        <RunHeader label="B" run={diff.b} />
      </div>
      <div className="mt-4 space-y-3">
        {diff.rows.map((row) => {
          const isFirst = row.position === diff.first_divergence;
          return (
            <div
              key={row.position}
              className={`rounded-lg border p-3 ${
                isFirst ? "border-amber-500" : row.changed.length ? "border-line" : "border-line opacity-60"
              }`}
            >
              <div className="mb-2 flex items-center gap-2 text-xs text-zinc-500">
                <span className="font-mono">step {row.position}</span>
                {isFirst && (
                  <span className="rounded-full bg-amber-500/15 px-2 py-0.5 font-medium text-amber-700 dark:text-amber-300">
                    first divergence
                  </span>
                )}
                <span>{row.changed.length ? `differs in: ${row.changed.join(", ")}` : "same"}</span>
              </div>
              <div className="grid grid-cols-2 gap-4">
                <StepCell step={row.a} changed={row.changed} />
                <StepCell step={row.b} changed={row.changed} />
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function RunHeader({ label, run }: { label: string; run: RunSummary }) {
  return (
    <Link href={`/runs/${run.id}`} className="block rounded-lg border border-line p-3 hover:bg-panel">
      <div className="flex items-center gap-2">
        <span className="font-mono text-xs text-zinc-500">{label}</span>
        <span className="truncate font-medium">{run.name}</span>
        <StatusBadge status={run.status} />
      </div>
      <div className="mt-1 font-mono text-xs text-zinc-500">
        {run.id.slice(0, 8)} · {run.step_count} steps · {duration(run.total_duration_ms)}
      </div>
    </Link>
  );
}

function StepCell({ step, changed }: { step: Step | null; changed: string[] }) {
  if (!step) {
    return <div className="rounded-md border border-dashed border-line p-3 text-sm text-zinc-500">No step</div>;
  }
  const fields = (["input", "output"] as const).filter((field) => changed.includes(field));
  return (
    <div className="min-w-0">
      <div className="flex items-center gap-2 text-sm">
        <KindBadge kind={step.kind} />
        <span className="truncate font-medium">{step.name}</span>
        <span className="ml-auto text-xs tabular-nums text-zinc-500">{duration(step.duration_ms)}</span>
      </div>
      {step.error && (
        <pre className="mt-2 overflow-auto rounded-md bg-red-500/10 p-2 font-mono text-xs whitespace-pre-wrap text-red-700 dark:text-red-300">
          {step.error}
        </pre>
      )}
      {fields.map((field) => (
        <div key={field} className="mt-2">
          <div className="text-[11px] uppercase tracking-wide text-zinc-500">{field}</div>
          <pre className="max-h-60 overflow-auto rounded-md bg-panel p-2 font-mono text-xs whitespace-pre-wrap break-words">
            {pretty(step[field])}
          </pre>
        </div>
      ))}
    </div>
  );
}
