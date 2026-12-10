"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import type { RunDetail, Step } from "@/lib/api";
import { cost, duration, pretty } from "@/lib/format";
import { KindBadge } from "./badges";

export function Timeline({ run }: { run: RunDetail }) {
  const router = useRouter();
  // Steps that arrived over the live stream since the page was rendered.
  const [streamed, setStreamed] = useState<Step[]>([]);
  const [live, setLive] = useState(false);
  const known = new Set(run.steps.map((step) => step.index));
  const steps = [...run.steps, ...streamed.filter((step) => !known.has(step.index))];

  const firstError = steps.find((step) => step.error);
  const [pickedId, setPickedId] = useState<number | null>(null);
  // Until the reader clicks a step, follow the first error, else the newest step.
  const selected =
    steps.find((step) => step.id === pickedId) ?? firstError ?? steps[steps.length - 1] ?? null;
  const longest = Math.max(1, ...steps.map((step) => step.duration_ms));

  // While the agent is still working, receive each step as the backend records it.
  const lastIndex = run.steps.length ? run.steps[run.steps.length - 1].index : -1;
  useEffect(() => {
    if (run.status !== "running") return;
    const source = new EventSource(`/api/runs/${run.id}/stream?after=${lastIndex}`);
    source.onopen = () => setLive(true);
    source.addEventListener("step", (event) => {
      const step: Step = JSON.parse((event as MessageEvent).data);
      setStreamed((current) =>
        current.some((s) => s.index === step.index) ? current : [...current, step],
      );
    });
    source.addEventListener("done", () => {
      source.close();
      setLive(false);
      router.refresh(); // pick up the final status, output and totals
    });
    // On a dropped connection the browser retries by itself; show that we are not live.
    source.onerror = () => setLive(false);
    return () => source.close();
    // lastIndex is read once per connection on purpose: reconnecting on every
    // refresh would replay steps the stream has already delivered.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [run.id, run.status, router]);

  const liveBadge = run.status === "running" && (
    <p className="mb-3 flex items-center gap-2 text-xs text-zinc-500" role="status">
      <span className={`h-2 w-2 rounded-full ${live ? "animate-pulse bg-emerald-500" : "bg-zinc-400"}`} />
      {live ? "Live: steps appear as the agent records them" : "Connecting to the live stream…"}
    </p>
  );

  if (steps.length === 0) {
    return (
      <div>
        {liveBadge}
        <p className="text-sm text-zinc-500">No steps recorded yet.</p>
      </div>
    );
  }

  return (
    <div>
      {liveBadge}
      <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
      <ol className="self-start overflow-hidden rounded-lg border border-line">
        {steps.map((step) => (
          <li key={step.id} className="border-t border-line first:border-t-0">
            <button
              onClick={() => setPickedId(step.id)}
              className={`w-full px-3 py-2 text-left hover:bg-panel ${
                step.id === selected?.id ? "bg-panel" : ""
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
