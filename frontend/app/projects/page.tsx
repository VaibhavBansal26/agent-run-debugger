import { NewProjectForm, ProjectCard } from "@/components/projects";
import { BACKEND_URL, currentUser, listProjects } from "@/lib/api";

export const metadata = { title: "Projects · Agent Run Debugger" };

export default async function Page() {
  const [projects, username] = await Promise.all([listProjects(), currentUser()]);

  return (
    <div>
      <h1 className="text-xl font-semibold">Projects</h1>
      <p className="mt-1 text-sm text-zinc-500">
        You see runs only from projects you belong to. An agent writes runs into a project with that
        project&apos;s API key.
      </p>
      <NewProjectForm />
      {projects.length === 0 ? (
        <p className="mt-6 rounded-lg border border-dashed border-line p-8 text-center text-sm text-zinc-500">
          You are not in any project yet.
        </p>
      ) : (
        <div className="mt-6 space-y-4">
          {projects.map((project) => (
            <ProjectCard key={project.id} project={project} me={username ?? ""} backendUrl={BACKEND_URL} />
          ))}
        </div>
      )}
    </div>
  );
}
