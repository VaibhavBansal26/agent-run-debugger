import Link from "next/link";
import { RunTable } from "@/components/run-table";
import { listRuns } from "@/lib/api";

const FILTERS = [
  { label: "All", value: "" },
  { label: "Failed", value: "failed" },
  { label: "Success", value: "success" },
  { label: "Running", value: "running" },
];

export default async function Page({
  searchParams,
}: {
  searchParams: Promise<{ status?: string; q?: string }>;
}) {
  const { status = "", q = "" } = await searchParams;
  const { count, results } = await listRuns({ status, q });

  return (
    <div>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="mr-auto text-xl font-semibold">
          Runs <span className="text-sm font-normal text-zinc-500">{count}</span>
        </h1>
        <nav className="flex gap-1 text-sm">
          {FILTERS.map((filter) => (
            <Link
              key={filter.value}
              href={{ pathname: "/", query: { ...(filter.value && { status: filter.value }), ...(q && { q }) } }}
              className={`rounded-md px-2.5 py-1 ${
                status === filter.value ? "bg-panel font-medium" : "text-zinc-500 hover:bg-panel"
              }`}
            >
              {filter.label}
            </Link>
          ))}
        </nav>
        <form className="flex">
          {status && <input type="hidden" name="status" value={status} />}
          <input
            name="q"
            defaultValue={q}
            placeholder="Search name or error"
            className="w-56 rounded-md border border-line bg-transparent px-2.5 py-1 text-sm"
          />
        </form>
      </div>
      {results.length > 0 ? (
        <RunTable runs={results} />
      ) : (
        <p className="rounded-lg border border-dashed border-line p-8 text-center text-sm text-zinc-500">
          No runs to show. You only see runs from projects you belong to:{" "}
          <Link href="/projects" className="underline">create a project</Link> to get an API key for
          your agent, or ask an owner to add you to theirs.
        </p>
      )}
    </div>
  );
}
