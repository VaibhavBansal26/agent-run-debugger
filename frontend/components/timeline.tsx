"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import type { RunDetail, RunNode, Step } from "@/lib/api";
import { cost, duration, pretty } from "@/lib/format";
import { AgentBadge, KindBadge, StatusBadge } from "./badges";

type Row =
  | { type: "step"; key: string; step: Step; depth: number; node: RunNode }
  | { type: "run"; key: string; node: RunNode; depth: number };

/** Flattens the run tree into display rows: each sub-agent run sits under the
 * step that started it, or, when that is unknown, after the last step that
 * began before it did. */
function buildRows(root: RunNode, descendants: RunNode[], collapsed: Set<string>): Row[] {
  const children = new Map<string, RunNode[]>();
  for (const node of descendants) {
    if (node.parent) children.set(node.parent, [...(children.get(node.parent) ?? []), node]);
  }
  const rows: Row[] = [];

  function visit(node: RunNode, depth: number) {
    const spans = new Set(node.steps.map((step) => step.span_id).filter(Boolean));
    const after = new Map<number, RunNode[]>(); // position in node.steps -> runs shown after it
    for (const child of children.get(node.id) ?? []) {
      let position = -1;
      if (spans.has(child.parent_span)) {
        position = node.steps.findIndex((step) => step.span_id === child.parent_span);
      } else {
        node.steps.forEach((step, i) => {
          if (step.started_at <= child.started_at) position = i;
        });
      }
      after.set(position, [...(after.get(position) ?? []), child]);
    }
    const showChildren = (position: number) => {
      for (const child of after.get(position) ?? []) {
        rows.push({ type: "run", key: `run-${child.id}`, node: child, depth: depth + 1 });
        if (!collapsed.has(child.id)) visit(child, depth + 1);
      }
    };
    showChildren(-1);
    node.steps.forEach((step, i) => {
      rows.push({ type: "step", key: `step-${step.id}`, step, depth, node });
      showChildren(i);
    });
  }

  visit(root, 0);
  return rows;
}

export function Timeline({ run }: { run: RunDetail }) {
  const router = useRouter();
  // Steps that arrived over the live stream since the page was rendered.
  const [streamed, setStreamed] = useState<Step[]>([]);
  const [live, setLive] = useState(false);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [agentFilter, setAgentFilter] = useState<string | null>(null);
  const known = new Set(run.steps.map((step) => step.index));
  const rootSteps = [...run.steps, ...streamed.filter((step) => !known.has(step.index))];

  const allRows = buildRows({ ...run, steps: rootSteps }, run.descendants, collapsed);
  const agents = [
    ...new Set(
      [run, ...run.descendants].flatMap((node) => [node.agent, ...node.steps.map((s) => s.agent)]),
    ),
  ].filter(Boolean);
  const rows = allRows.filter(
    (row) => !agentFilter || row.type === "run" || row.step.agent === agentFilter,
  );
  const stepRows = rows.filter((row) => row.type === "step");

  const culprit = run.explanation;
  const isCulprit = (row: Extract<Row, { type: "step" }>) =>
    culprit != null &&
    culprit.culprit_step === row.step.index &&
    (culprit.culprit_run_id ?? run.id) === row.node.id;

  // An error usually surfaces in every run above the one where it happened, so
  // of the failed steps prefer the most deeply nested: it is closest to the cause.
  const firstError = stepRows
    .filter((row) => row.step.error)
    .reduce<(typeof stepRows)[number] | undefined>(
      (best, row) => (best && best.depth >= row.depth ? best : row),
      undefined,
    );
  const [pickedId, setPickedId] = useState<number | null>(null);
  // Until the reader clicks a step, follow the first error, else the newest step.
  const selected =
    stepRows.find((row) => row.step.id === pickedId) ??
    firstError ??
    stepRows[stepRows.length - 1] ??
    null;
  const longest = Math.max(1, ...stepRows.map((row) => row.step.duration_ms));

  // While the agent is still working, receive each step as the backend records it.
  const lastIndex = run.steps.length ? run.steps[run.steps.length - 1].index : -1;
  useEffect(() => {
    if (run.status !== "running") return;
    const source = new EventSource(`/api/runs/${run.id}/stream?after=${lastIndex}`);
    let refreshTimer: ReturnType<typeof setTimeout> | null = null;
    source.onopen = () => setLive(true);
    source.addEventListener("step", (event) => {
      const step: Step = JSON.parse((event as MessageEvent).data);
      setStreamed((current) =>
        current.some((s) => s.index === step.index) ? current : [...current, step],
      );
    });
    // Something changed in a sub-agent run: reload the tree, at most twice a second.
    source.addEventListener("tree", () => {
      refreshTimer ??= setTimeout(() => {
        refreshTimer = null;
        router.refresh();
      }, 500);
    });
    source.addEventListener("done", () => {
      source.close();
      setLive(false);
      router.refresh(); // pick up the final status, output and totals
    });
    // On a dropped connection the browser retries by itself; show that we are not live.
    source.onerror = () => setLive(false);
    return () => {
      if (refreshTimer) clearTimeout(refreshTimer);
      source.close();
    };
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

  if (allRows.length === 0) {
    return (
      <div>
        {liveBadge}
        <p className="text-sm text-zinc-500">No steps recorded yet.</p>
      </div>
    );
  }

  function toggle(id: string) {
    setCollapsed((current) => {
      const next = new Set(current);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }

  return (
    <div>
      {liveBadge}
      {agents.length > 1 && (
        <div className="mb-3 flex flex-wrap items-center gap-1.5 text-xs" role="group" aria-label="Filter steps by agent">
          <span className="text-zinc-500">Agent:</span>
          {[null, ...agents].map((agent) => (
            <button
              key={agent ?? "all"}
              onClick={() => setAgentFilter(agent)}
              aria-pressed={agentFilter === agent}
              className={`rounded-full border px-2 py-0.5 ${
                agentFilter === agent ? "border-foreground font-medium" : "border-line text-zinc-500"
              }`}
            >
              {agent ?? "All"}
            </button>
          ))}
        </div>
      )}
      <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
      <ol className="self-start overflow-hidden rounded-lg border border-line">
        {rows.map((row) => (
          <li
            key={row.key}
            className="border-t border-line first:border-t-0"
            style={{ paddingLeft: `${row.depth * 16}px` }}
          >
            {row.type === "run" ? (
              <div className="flex items-center gap-2 border-l-2 border-zinc-400 bg-panel/60 px-3 py-1.5 text-sm">
                <button
                  onClick={() => toggle(row.node.id)}
                  aria-expanded={!collapsed.has(row.node.id)}
                  aria-label={`${collapsed.has(row.node.id) ? "Expand" : "Collapse"} sub-agent run ${row.node.name}`}
                  className="w-4 text-xs text-zinc-500"
                >
                  {collapsed.has(row.node.id) ? "▸" : "▾"}
                </button>
                {row.node.agent && <AgentBadge agent={row.node.agent} />}
                <Link href={`/runs/${row.node.id}`} className="truncate font-medium hover:underline">
                  {row.node.name}
                </Link>
                <StatusBadge status={row.node.status} />
                <span className="ml-auto whitespace-nowrap text-xs tabular-nums text-zinc-500">
                  {row.node.step_count} {row.node.step_count === 1 ? "step" : "steps"}
                  {Number(row.node.total_cost_usd) > 0 && ` · ${cost(row.node.total_cost_usd)}`}
                </span>
              </div>
            ) : (
              <button
                onClick={() => setPickedId(row.step.id)}
                className={`w-full px-3 py-2 text-left hover:bg-panel ${
                  row.depth > 0 ? "border-l-2 border-zinc-400" : ""
                } ${row.step.id === selected?.step.id ? "bg-panel" : ""}`}
              >
                <div className="flex items-center gap-2 text-sm">
                  <span className="w-5 text-right font-mono text-xs text-zinc-400">{row.step.index}</span>
                  <KindBadge kind={row.step.kind} />
                  <span className="truncate font-medium">{row.step.name}</span>
                  {agents.length > 1 && row.step.agent && row.step.agent !== row.node.agent && (
                    <AgentBadge agent={row.step.agent} />
                  )}
                  {isCulprit(row) && (
                    <span className="rounded bg-amber-500/15 px-1.5 text-xs text-amber-700 dark:text-amber-300">
                      culprit
                    </span>
                  )}
                  {row.step.error && <span className="text-xs text-red-600 dark:text-red-400">error</span>}
                  <span className="ml-auto text-xs tabular-nums text-zinc-500">
                    {duration(row.step.duration_ms)}
                  </span>
                </div>
                <div className="mt-1.5 ml-7 h-1 rounded bg-line">
                  <div
                    className={`h-1 rounded ${row.step.error ? "bg-red-500" : "bg-zinc-500"}`}
                    style={{ width: `${Math.max(2, (row.step.duration_ms / longest) * 100)}%` }}
                  />
                </div>
              </button>
            )}
          </li>
        ))}
      </ol>
      {selected && <StepInspector step={selected.step} node={selected.node} isRoot={selected.node.id === run.id} />}
      </div>
    </div>
  );
}

function StepInspector({ step, node, isRoot }: { step: Step; node: RunNode; isRoot: boolean }) {
  return (
    <section className="min-w-0 rounded-lg border border-line p-4">
      <div className="flex flex-wrap items-center gap-2">
        <KindBadge kind={step.kind} />
        <h2 className="font-semibold">{step.name}</h2>
        {(step.agent || node.agent) && <AgentBadge agent={step.agent || node.agent} />}
      </div>
      {!isRoot && (
        <p className="mt-1 text-xs text-zinc-500">
          Step {step.index} of sub-agent run{" "}
          <Link href={`/runs/${node.id}`} className="underline">{node.name}</Link>
        </p>
      )}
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
