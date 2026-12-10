"use client";

import Link from "next/link";
import { useActionState } from "react";
import { signup } from "@/app/actions";

const field = "mt-1 w-full rounded-md border border-line bg-transparent px-3 py-2 text-sm";

export function SignupForm() {
  const [error, action, pending] = useActionState(signup, null);

  return (
    <form action={action} className="mt-6 space-y-4">
      <label className="block text-sm">
        Username
        <input name="username" autoComplete="username" required autoFocus className={field} />
      </label>
      <label className="block text-sm">
        Password
        <input name="password" type="password" autoComplete="new-password" required minLength={8} className={field} />
      </label>
      <label className="block text-sm">
        Confirm password
        <input name="confirm" type="password" autoComplete="new-password" required className={field} />
      </label>
      {error && (
        <p role="alert" className="rounded-md bg-red-500/10 p-3 text-sm text-red-700 dark:text-red-300">
          {error}
        </p>
      )}
      <button
        disabled={pending}
        className="w-full rounded-md bg-foreground px-3 py-2 text-sm font-medium text-background disabled:opacity-50"
      >
        {pending ? "Creating account…" : "Create account"}
      </button>
      <p className="text-center text-sm text-zinc-500">
        Already have an account?{" "}
        <Link href="/login" className="underline">Sign in</Link>
      </p>
    </form>
  );
}
