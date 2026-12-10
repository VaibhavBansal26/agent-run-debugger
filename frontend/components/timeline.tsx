"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import type { RunDetail, Step } from "@/lib/api";
import { cost, duration, pretty } from "@/lib/format";
import { KindBadge } from "./badges";

export function Timeline({ run }: { run: RunDetail }) {
  const router = useRouter();
  const firstError = run.steps.find((step) => step.error);
  const [selectedId, setSelectedId] = useState<number | null>(
    (firstError ?? run.steps[0])?.id ?? null,
  );
  const selected = run.steps.find((step) => step.id === selectedId) ?? null;
  const longest = Math.max(1, ...run.steps.map((step) => step.duration_ms));

  // While the agent is still working, pull new steps every two seconds.
  useEffect(() => {
    if (run.status !== "running") return;
    const timer = setInterval(() => router.refresh(), 2000);
    return () => clearInterval(timer);
  }, [run.status, router]);

  if (run.steps.length === 0) {
    return <p className="text-sm text-zinc-500">No steps recorded yet.</p>;
  }

  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
      <ol className="self-start overflow-hidden rounded-lg border border-line">
        {run.steps.map((step) => (
          <li key={step.id} className="border-t border-line first:border-t-0">
            <button
              onClick={() => setSelectedId(step.id)}
              className={`w-full px-3 py-2 text-left hover:bg-panel ${
                step.id === selectedId ? "bg-panel" : ""
              }`}
            >
              <div className="flex items-center gap-2 text-sm">
                <span className="w-5 text-right font-mono text-xs text-zinc-400">{step.index}</span>
                <KindBadge kind={step.kind} />
                <span className="truncate font-medium">{step.name}</span>
                {step.error && <span className="text-xs text-red-600 dark:text-red-400">error</span>}
                <span className="ml-auto text-xs tabular-nums text-zinc-500">
                  {duration(step.duration_ms)}
                </span>
              </div>
              <div className="mt-1.5 ml-7 h-1 rounded bg-line">
                <div
                  className={`h-1 rounded ${step.error ? "bg-red-500" : "bg-zinc-500"}`}
                  style={{ width: `${Math.max(2, (step.duration_ms / longest) * 100)}%` }}
                />
              </div>
            </button>
          </li>
        ))}
      </ol>
      {selected && <StepInspector step={selected} />}
    </div>
  );
}

function StepInspector({ step }: { step: Step }) {
  return (
    <section className="min-w-0 rounded-lg border border-line p-4">
      <div className="flex flex-wrap items-center gap-2">
        <KindBadge kind={step.kind} />
        <h2 className="font-semibold">{step.name}</h2>
      </div>
      <dl className="mt-3 grid grid-cols-2 gap-x-4 gap-y-2 text-sm sm:grid-cols-4">
        <Fact label="Time" value={duration(step.duration_ms)} />
        <Fact label="Model" value={step.model || "–"} />
        <Fact label="Tokens in / out" value={`${step.input_tokens} / ${step.output_tokens}`} />
        <Fact label="Cost" value={cost(step.cost_usd)} />
      </dl>
      {step.error && (
        <Payload title="Error" tone="error">{step.error}</Payload>
      )}
      <Payload title="Input">{pretty(step.input)}</Payload>
      <Payload title="Output">{pretty(step.output)}</Payload>
    </section>
  );
}

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-xs text-zinc-500">{label}</dt>
      <dd className="truncate tabular-nums">{value}</dd>
    </div>
  );
}

export function Payload({
  title,
  tone,
  children,
}: {
  title: string;
  tone?: "error";
  children: string;
}) {
  return (
    <div className="mt-4">
      <h3 className="mb-1 text-xs font-medium uppercase tracking-wide text-zinc-500">{title}</h3>
      <pre
        className={`max-h-80 overflow-auto rounded-md p-3 font-mono text-xs whitespace-pre-wrap break-words ${
          tone === "error" ? "bg-red-500/10 text-red-700 dark:text-red-300" : "bg-panel"
        }`}
      >
        {children}
      </pre>
    </div>
  );
}
