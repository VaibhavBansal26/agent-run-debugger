import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";

// Kept in step with SESSION_COOKIE in lib/api.ts (proxy should not import app modules).
const SESSION_COOKIE = "session";

/**
 * Sends visitors without a session cookie to the login page before any page
 * renders. This is a convenience, not the security boundary: the backend
 * checks the token on every request.
 */
export function proxy(request: NextRequest) {
  const signedIn = request.cookies.has(SESSION_COOKIE);
  const isPublic = ["/login", "/signup"].includes(request.nextUrl.pathname);
  if (!signedIn && !isPublic) return NextResponse.redirect(new URL("/login", request.url));
  return NextResponse.next();
}

export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
