import { LoginForm } from "@/components/login-form";

export const metadata = { title: "Sign in · Agent Run Debugger" };

export default function Page() {
  return (
    <div className="mx-auto mt-16 max-w-sm">
      <h1 className="text-xl font-semibold">Sign in</h1>
      <p className="mt-1 text-sm text-zinc-500">Use your Agent Run Debugger account.</p>
      <LoginForm />
    </div>
  );
}
