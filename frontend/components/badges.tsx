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
