"use client";

import { useActionState, useState, useTransition } from "react";
import { addMember, createProject, removeMember, setRedaction } from "@/app/actions";
import type { Project } from "@/lib/api";

const input = "rounded-md border border-line bg-transparent px-2.5 py-1.5 text-sm";
const button = "rounded-md bg-foreground px-3 py-1.5 text-sm font-medium text-background disabled:opacity-50";

function ErrorNote({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <p role="alert" className="mt-2 rounded-md bg-red-500/10 p-2 text-sm text-red-700 dark:text-red-300">
      {message}
    </p>
  );
}

export function NewProjectForm() {
  const [error, action, pending] = useActionState(createProject, null);
  return (
    <div className="mt-5">
      <form action={action} className="flex flex-wrap gap-2">
        <input name="name" required maxLength={200} placeholder="New project name" aria-label="New project name" className={`${input} w-64`} />
        <button disabled={pending} className={button}>{pending ? "Creating…" : "Create project"}</button>
      </form>
      <ErrorNote message={error} />
    </div>
  );
}

export function ProjectCard({
  project,
  me,
  backendUrl,
}: {
  project: Project;
  me: string;
  backendUrl: string;
}) {
  const isOwner = project.role === "owner";
  const [addError, addAction, adding] = useActionState(addMember.bind(null, project.id), null);
  const [removeError, setRemoveError] = useState<string | null>(null);
  const [removing, startRemoving] = useTransition();
  const [showKey, setShowKey] = useState(false);
  const [redactError, setRedactError] = useState<string | null>(null);
  const [savingRedaction, startSavingRedaction] = useTransition();

  function toggleRedaction(on: boolean) {
    setRedactError(null);
    startSavingRedaction(async () => setRedactError(await setRedaction(project.id, on)));
  }

  function remove(userId: number) {
    setRemoveError(null);
    startRemoving(async () => setRemoveError(await removeMember(project.id, userId)));
  }

  return (
    <section className="rounded-lg border border-line p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="font-semibold">{project.name}</h2>
        <span className="rounded-full bg-panel px-2 py-0.5 text-xs">{project.role}</span>
        <span className="ml-auto text-xs text-zinc-500">
          {project.run_count} {project.run_count === 1 ? "run" : "runs"}
        </span>
      </div>

      {project.api_key && (
        <div className="mt-3 text-sm">
          <div className="text-xs font-medium uppercase tracking-wide text-zinc-500">Agent API key</div>
          <div className="mt-1 flex flex-wrap items-center gap-2">
            <code className="rounded bg-panel px-2 py-1 font-mono text-xs break-all">
              {showKey ? project.api_key : "•".repeat(24)}
            </code>
            <button onClick={() => setShowKey(!showKey)} className="text-xs underline">
              {showKey ? "Hide" : "Show"}
            </button>
          </div>
          {showKey && (
            <div className="mt-2 text-xs text-zinc-500">
              <p>Python: set this as <code className="font-mono">AGENTDEBUG_KEY</code>.</p>
              <p className="mt-1">
                Any other language: use this as your Anthropic base URL and change nothing else.
              </p>
              <code className="mt-1 block rounded bg-panel px-2 py-1 font-mono break-all text-foreground">
                {backendUrl}/proxy/{project.api_key}
              </code>
              <p className="mt-2">Already emitting OpenTelemetry traces: add these to the agent&apos;s environment.</p>
              <code className="mt-1 block rounded bg-panel px-2 py-1 font-mono break-all text-foreground">
                OTEL_EXPORTER_OTLP_ENDPOINT={backendUrl}/otel
                <br />
                OTEL_EXPORTER_OTLP_HEADERS=x-agentdebug-key={project.api_key}
              </code>
            </div>
          )}
        </div>
      )}

      <div className="mt-4 text-xs font-medium uppercase tracking-wide text-zinc-500">Customer data</div>
      <label className="mt-1 flex items-start gap-2 text-sm">
        <input
          type="checkbox"
          className="mt-1"
          checked={project.redact_on_ingest}
          disabled={!isOwner || savingRedaction}
          onChange={(event) => toggleRedaction(event.target.checked)}
        />
        <span>
          Redact customer data and secrets before storing runs
          <span className="block text-xs text-zinc-500">
            Masks emails, phone numbers, card numbers, API keys and fields such as address or
            password in new runs. Names and addresses written in free text are not detected.
            {!isOwner && " Only an owner can change this."}
          </span>
        </span>
      </label>
      <ErrorNote message={redactError} />

      <div className="mt-4 text-xs font-medium uppercase tracking-wide text-zinc-500">Members</div>
      <ul className="mt-1 divide-y divide-line text-sm">
        {project.members.map((member) => (
          <li key={member.user_id} className="flex items-center gap-2 py-1.5">
            <span>{member.username}</span>
            {member.username === me && <span className="text-xs text-zinc-500">(you)</span>}
            <span className="text-xs text-zinc-500">{member.role}</span>
            {(isOwner || member.username === me) && (
              <button
                onClick={() => remove(member.user_id)}
                disabled={removing}
                className="ml-auto text-xs text-red-600 underline disabled:opacity-50 dark:text-red-400"
              >
                {member.username === me ? "Leave" : "Remove"}
              </button>
            )}
          </li>
        ))}
      </ul>
      <ErrorNote message={removeError} />

      {isOwner && (
        <>
          <form action={addAction} className="mt-3 flex flex-wrap gap-2">
            <input name="username" required placeholder="Username to add" aria-label={`Username to add to ${project.name}`} className={`${input} w-48`} />
            <select name="role" aria-label="Role" className={input} defaultValue="member">
              <option value="member">member</option>
              <option value="owner">owner</option>
            </select>
            <button disabled={adding} className={button}>{adding ? "Adding…" : "Add member"}</button>
          </form>
          <ErrorNote message={addError} />
        </>
      )}
    </section>
  );
}
