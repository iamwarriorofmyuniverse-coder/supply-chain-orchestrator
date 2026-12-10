import type { NextRequest } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type RouteContext = {
  params: Promise<{ path: string[] }>;
};

function getBackendOrigin(): string {
  const raw = process.env.BACKEND_INTERNAL_URL || "http://127.0.0.1:8000";
  return raw.replace(/\/$/, "");
}

async function proxyToBackend(request: NextRequest, context: RouteContext): Promise<Response> {
  const { path } = await context.params;
  if (!path || path.length === 0 || path.some((seg) => seg === ".." || seg === ".")) {
    return Response.json(
      { code: "INVALID_PROXY_PATH", message: "Invalid backend proxy path." },
      { status: 400 },
    );
  }

  const targetPath = path.map((seg) => encodeURIComponent(seg)).join("/");
  const targetUrl = `${getBackendOrigin()}/${targetPath}${request.nextUrl.search}`;

  const forwardHeaders = new Headers();
  const contentType = request.headers.get("content-type");
  const accept = request.headers.get("accept");
  const traceId = request.headers.get("x-trace-id");
  if (contentType) forwardHeaders.set("content-type", contentType);
  if (accept) forwardHeaders.set("accept", accept);
  if (traceId) forwardHeaders.set("x-trace-id", traceId);

  const method = request.method.toUpperCase();
  const hasBody = method !== "GET" && method !== "HEAD";
  const bodyBuffer = hasBody ? await request.arrayBuffer() : undefined;

  try {
    const upstream = await fetch(targetUrl, {
      method,
      headers: forwardHeaders,
      body: bodyBuffer && bodyBuffer.byteLength > 0 ? bodyBuffer : undefined,
      cache: "no-store",
      signal: request.signal,
    });

    const responseHeaders = new Headers();
    const upstreamType = upstream.headers.get("content-type");
    if (upstreamType) responseHeaders.set("content-type", upstreamType);
    responseHeaders.set("cache-control", "no-cache, no-transform");

    if (upstreamType?.includes("text/event-stream")) {
      responseHeaders.set("connection", "keep-alive");
      responseHeaders.set("x-accel-buffering", "no");
    }

    return new Response(upstream.body, {
      status: upstream.status,
      headers: responseHeaders,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      return new Response(null, { status: 499 });
    }
    const detail = err instanceof Error ? err.message : "Backend connection failed";
    return Response.json(
      { code: "BACKEND_UNAVAILABLE", message: `FastAPI backend unreachable: ${detail}` },
      { status: 502 },
    );
  }
}

export async function GET(request: NextRequest, context: RouteContext): Promise<Response> {
  return proxyToBackend(request, context);
}

export async function POST(request: NextRequest, context: RouteContext): Promise<Response> {
  return proxyToBackend(request, context);
}

export async function PUT(request: NextRequest, context: RouteContext): Promise<Response> {
  return proxyToBackend(request, context);
}

export async function PATCH(request: NextRequest, context: RouteContext): Promise<Response> {
  return proxyToBackend(request, context);
}

export async function DELETE(request: NextRequest, context: RouteContext): Promise<Response> {
  return proxyToBackend(request, context);
}
