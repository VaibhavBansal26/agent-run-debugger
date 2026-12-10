"use server";

import { refresh } from "next/cache";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { mutate, requestExplanation, SESSION_COOKIE, signIn, signOut, signUp } from "@/lib/api";

export async function explainRun(id: string, regenerate: boolean): Promise<string | null> {
  const error = await requestExplanation(id, regenerate);
  if (!error) refresh();
  return error;
}

async function startSession(token: string) {
  (await cookies()).set(SESSION_COOKIE, token, {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
    maxAge: 60 * 60 * 24 * 7,
  });
}

export async function login(_previous: string | null, form: FormData): Promise<string | null> {
  const username = String(form.get("username") ?? "").trim();
  const password = String(form.get("password") ?? "");
  if (!username || !password) return "Enter your username and password.";

  const result = await signIn(username, password);
  if ("error" in result) return result.error;
  await startSession(result.token);
  redirect("/");
}

export async function signup(_previous: string | null, form: FormData): Promise<string | null> {
  const username = String(form.get("username") ?? "").trim();
  const password = String(form.get("password") ?? "");
  if (!username || !password) return "Choose a username and a password.";
  if (password !== String(form.get("confirm") ?? "")) return "The two passwords do not match.";

  const result = await signUp(username, password);
  if ("error" in result) return result.error;
  await startSession(result.token);
  redirect("/projects");
}

export async function createProject(_previous: string | null, form: FormData): Promise<string | null> {
  const error = await mutate("POST", "projects/", { name: String(form.get("name") ?? "").trim() });
  if (!error) refresh();
  return error;
}

export async function addMember(projectId: number, _previous: string | null, form: FormData) {
  const error = await mutate("POST", `projects/${projectId}/members/`, {
    username: String(form.get("username") ?? "").trim(),
    role: String(form.get("role") ?? "member"),
  });
  if (!error) refresh();
  return error;
}

export async function setRedaction(projectId: number, on: boolean): Promise<string | null> {
  const error = await mutate("PATCH", `projects/${projectId}/`, { redact_on_ingest: on });
  if (!error) refresh();
  return error;
}

export async function removeMember(projectId: number, userId: number): Promise<string | null> {
  const error = await mutate("DELETE", `projects/${projectId}/members/${userId}/`);
  if (!error) refresh();
  return error;
}

export async function logout() {
  await signOut();
  (await cookies()).delete(SESSION_COOKIE);
  redirect("/login");
}
