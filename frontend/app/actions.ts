"use server";

import { refresh } from "next/cache";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { requestExplanation, SESSION_COOKIE, signIn, signOut } from "@/lib/api";

export async function explainRun(id: string, regenerate: boolean): Promise<string | null> {
  const error = await requestExplanation(id, regenerate);
  if (!error) refresh();
  return error;
}

export async function login(_previous: string | null, form: FormData): Promise<string | null> {
  const username = String(form.get("username") ?? "").trim();
  const password = String(form.get("password") ?? "");
  if (!username || !password) return "Enter your username and password.";

  const result = await signIn(username, password);
  if ("error" in result) return result.error;

  (await cookies()).set(SESSION_COOKIE, result.token, {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge: 60 * 60 * 24 * 7,
  });
  redirect("/");
}

export async function logout() {
  await signOut();
  (await cookies()).delete(SESSION_COOKIE);
  redirect("/login");
}
