"use client";

import Link from "next/link";
import { useState, useTransition } from "react";
import { explainRun } from "@/app/actions";
import type { RunDetail } from "@/lib/api";
import { dateTime } from "@/lib/format";

export function ExplanationPanel({ run }: { run: RunDetail }) {
  const [pending, startTransition] = useTransition();
  const [error, setError] = useState<string | null>(null);
  const explanation = run.explanation;
  const culpritRun =
    explanation?.culprit_run_id && explanation.culprit_run_id !== run.id
      ? run.descendants.find((child) => child.id === explanation.culprit_run_id)
      : undefined;

  function ask(regenerate: boolean) {
    setError(null);
    startTransition(async () => {
      setError(await explainRun(run.id, regenerate));
    });
  }

  return (
    <section className="mt-6 rounded-lg border border-line p-4">
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="mr-auto text-sm font-semibold uppercase tracking-wide text-zinc-500">
          {run.status === "failed" ? "Failure explanation" : "Run analysis"}
        </h2>
        {explanation && run.explained_at && (
          <span className="text-xs text-zinc-500">
            {run.explanation_model} · {dateTime(run.explained_at)}
          </span>
        )}
        <button
          onClick={() => ask(explanation !== null)}
          disabled={pending}
          className="rounded-md bg-foreground px-3 py-1.5 text-sm font-medium text-background disabled:opacity-50"
        >
          {pending ? "Asking Claude…" : explanation ? "Regenerate" : "Explain with Claude"}
        </button>
      </div>

      {error && (
        <p role="alert" className="mt-3 rounded-md bg-red-500/10 p-3 text-sm text-red-700 dark:text-red-300">
          {error}
        </p>
      )}

      {explanation ? (
        <div className="mt-3 space-y-3 text-sm">
          <p className="text-base">{explanation.summary}</p>
          {explanation.culprit_step !== null && (
            <p>
              <span className="rounded bg-amber-500/15 px-2 py-0.5 font-mono text-xs text-amber-700 dark:text-amber-300">
                step {explanation.culprit_step}
              </span>{" "}
              {culpritRun && (
                <>
                  of sub-agent{" "}
                  <Link href={`/runs/${culpritRun.id}`} className="font-medium underline">
                    {culpritRun.agent || culpritRun.name}
                  </Link>{" "}
                </>
              )}
              is where it started.
            </p>
          )}
          <Part title="Root cause">{explanation.root_cause}</Part>
          {explanation.evidence.length > 0 && (
            <div>
              <h3 className="text-xs font-medium uppercase tracking-wide text-zinc-500">Evidence</h3>
              <ul className="mt-1 list-disc space-y-1 pl-5">
                {explanation.evidence.map((point, i) => <li key={i}>{point}</li>)}
              </ul>
            </div>
          )}
          <Part title="Suggested fix">{explanation.suggested_fix}</Part>
        </div>
      ) : (
        !error && (
          <p className="mt-2 text-sm text-zinc-500">
            Sends this run&apos;s full trace{run.descendants.length > 0 && ", including its sub-agent runs,"} to
            Claude and stores the answer with the run.
          </p>
        )
      )}
    </section>
  );
}

function Part({ title, children }: { title: string; children: string }) {
  return (
    <div>
      <h3 className="text-xs font-medium uppercase tracking-wide text-zinc-500">{title}</h3>
      <p className="mt-1 whitespace-pre-wrap">{children}</p>
    </div>
  );
}
