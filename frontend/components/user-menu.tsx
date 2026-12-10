import { logout } from "@/app/actions";
import { currentUser } from "@/lib/api";

export async function UserMenu() {
  const username = await currentUser();
  if (!username) return null;
  return (
    <form action={logout} className="ml-auto flex items-center gap-3 text-sm">
      <span className="text-zinc-500">{username}</span>
      <button className="rounded-md border border-line px-2.5 py-1 hover:bg-panel">Sign out</button>
    </form>
  );
}
