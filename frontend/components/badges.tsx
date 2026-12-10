import type { Status, Step } from "@/lib/api";

const statusStyle: Record<Status, string> = {
  success: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
  failed: "bg-red-500/15 text-red-700 dark:text-red-300",
  running: "bg-amber-500/15 text-amber-700 dark:text-amber-300",
};

export function StatusBadge({ status }: { status: Status }) {
  return (
    <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${statusStyle[status]}`}>
      {status}
    </span>
  );
}

const kindStyle: Record<Step["kind"], string> = {
  llm: "bg-violet-500/15 text-violet-700 dark:text-violet-300",
  tool: "bg-sky-500/15 text-sky-700 dark:text-sky-300",
  note: "bg-zinc-500/15 text-zinc-600 dark:text-zinc-300",
};

export function KindBadge({ kind }: { kind: Step["kind"] }) {
  return (
    <span className={`rounded px-1.5 py-0.5 font-mono text-[11px] uppercase ${kindStyle[kind]}`}>
      {kind}
    </span>
  );
}

// One colour per agent label, picked by hashing the label so it is stable
// across pages. Colour only helps tell agents apart; the label is always shown.
const agentStyle = [
  "bg-sky-500/15 text-sky-700 dark:text-sky-300",
  "bg-fuchsia-500/15 text-fuchsia-700 dark:text-fuchsia-300",
  "bg-teal-500/15 text-teal-700 dark:text-teal-300",
  "bg-orange-500/15 text-orange-700 dark:text-orange-300",
  "bg-indigo-500/15 text-indigo-700 dark:text-indigo-300",
  "bg-lime-500/15 text-lime-700 dark:text-lime-300",
];

export function AgentBadge({ agent }: { agent: string }) {
  let hash = 0;
  for (const char of agent) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return (
    <span className={`rounded-full px-2 py-0.5 text-xs ${agentStyle[hash % agentStyle.length]}`}>
      {agent}
    </span>
  );
}
