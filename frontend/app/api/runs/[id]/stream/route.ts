import { openRunStream } from "@/lib/api";

/**
 * Relays the backend's event stream to the browser. The browser cannot call
 * the backend itself because the session token lives in an httpOnly cookie.
 */
export async function GET(request: Request, { params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const after = new URL(request.url).searchParams.get("after") ?? "-1";
  // request.signal closes the backend stream when the browser goes away.
  const upstream = await openRunStream(id, after, request.signal);
  if (!upstream.ok || !upstream.body) {
    return new Response(null, { status: upstream.status === 200 ? 502 : upstream.status });
  }
  return new Response(upstream.body, {
    headers: {
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-cache, no-transform",
      "X-Accel-Buffering": "no",
      // Stops Next.js gzip-compressing the stream, which would hold events
      // back in a buffer until the run ends.
      "Content-Encoding": "none",
    },
  });
}
