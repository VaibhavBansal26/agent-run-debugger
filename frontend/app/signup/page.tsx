import { SignupForm } from "@/components/signup-form";

export const metadata = { title: "Create account · Agent Run Debugger" };

export default function Page() {
  return (
    <div className="mx-auto mt-16 max-w-sm">
      <h1 className="text-xl font-semibold">Create an account</h1>
      <p className="mt-1 text-sm text-zinc-500">
        A new account starts with no projects. Create one, or ask an owner to add you.
      </p>
      <SignupForm />
    </div>
  );
}
