// Shared fetch helper for talking to the Django control plane. Feature pages
// should import this instead of rolling their own fetch/CSRF handling.

// Base URL of the control plane. In production the app and the API share one origin
// behind the reverse proxy, so the build sets NEXT_PUBLIC_API_BASE="" (relative URLs).
// Unset (local dev) falls back to the Django dev server.
export const API_BASE = (process.env.NEXT_PUBLIC_API_BASE ?? "http://localhost:8000").replace(/\/+$/, "");

function getCookie(name: string): string | null {
  if (typeof document === "undefined") return null;
  const match = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : null;
}

export async function apiFetch(path: string, options: RequestInit = {}): Promise<Response> {
  const method = (options.method || "GET").toUpperCase();
  const headers = new Headers(options.headers);
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    const csrfToken = getCookie("csrftoken");
    if (csrfToken) headers.set("X-CSRFToken", csrfToken);
  }
  if (options.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  return fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
    credentials: "include",
  });
}

export async function apiJson<T>(path: string, options: RequestInit = {}): Promise<T> {
  const res = await apiFetch(path, options);
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(`API ${res.status} ${path}: ${text}`);
  }
  return res.json() as Promise<T>;
}

export function wsUrl(path: string): string {
  // Same-origin deployment: derive ws(s):// from the page's own origin.
  const origin = API_BASE || (typeof window !== "undefined" ? window.location.origin : "");
  return `${origin.replace(/^http/, "ws")}${path}`;
}
