// Fetch wrapper for the cookie-based session.
// - Cookies are httpOnly and same-origin (Vite proxies /api), so fetch sends them itself.
// - Every request carries X-Requested-With (the backend's CSRF check for writes).
// - On 401 it tries POST /api/auth/refresh once, then reports the session as ended.

let onSessionEnded = () => {};
let refreshing = null;

export function setSessionEndedHandler(fn) {
  onSessionEnded = fn;
}

const BASE_HEADERS = { "X-Requested-With": "XMLHttpRequest" };

async function refreshSession() {
  if (!refreshing) {
    refreshing = fetch("/api/auth/refresh", { method: "POST", headers: BASE_HEADERS })
      .then((r) => r.ok)
      .finally(() => {
        refreshing = null;
      });
  }
  return refreshing;
}

async function rawFetch(path, opts = {}, { retry = true } = {}) {
  const res = await fetch(path, { ...opts, headers: { ...BASE_HEADERS, ...(opts.headers || {}) } });
  if (res.status === 401 && retry && !path.startsWith("/api/auth/")) {
    if (await refreshSession()) return rawFetch(path, opts, { retry: false });
    onSessionEnded();
  }
  return res;
}

async function errorDetail(res) {
  try {
    const err = await res.json();
    if (typeof err.detail === "string") return err.detail;
    if (Array.isArray(err.detail)) return err.detail.map((d) => d.msg).join("; ");
  } catch {
    // ignore parse errors
  }
  return `Request failed (${res.status})`;
}

export async function apiFetch(path, { method = "GET", body, headers = {} } = {}) {
  const opts = { method, headers: { ...headers } };
  if (body instanceof FormData) {
    opts.body = body;
  } else if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await rawFetch(path, opts);
  if (!res.ok) {
    const err = new Error(await errorDetail(res));
    err.status = res.status;
    throw err;
  }
  return res.json();
}

export const auth = {
  me: () => apiFetch("/api/auth/me"),
  login: (username, password) => apiFetch("/api/auth/login", { method: "POST", body: { username, password } }),
  logout: () => apiFetch("/api/auth/logout", { method: "POST" }),
  changePassword: (current_password, new_password) =>
    apiFetch("/api/auth/password", { method: "POST", body: { current_password, new_password } }),
};

export async function streamChat({ message, conversationId, asOnDate, onToken, onDone }) {
  const res = await rawFetch("/api/chat/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      message,
      conversation_id: conversationId || null,
      as_on_date: asOnDate || null,
    }),
  });
  if (!res.ok) throw new Error(await errorDetail(res));

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split("\n\n");
    buffer = parts.pop() || "";
    for (const part of parts) {
      const line = part.trim();
      if (!line.startsWith("data:")) continue;
      const payload = JSON.parse(line.slice(5).trim());
      if (payload.type === "token") onToken(payload.text);
      else if (payload.type === "done") onDone(payload);
    }
  }
}

function versionQuery(params) {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== null && v !== undefined && v !== "") qs.set(k, v);
  });
  const s = qs.toString();
  return s ? `?${s}` : "";
}

export async function fetchPageImageUrl({ docId, pageNumber, chunkId, versionId }) {
  const res = await rawFetch(
    `/api/documents/${docId}/page/${pageNumber}${versionQuery({ chunk_id: chunkId, version_id: versionId })}`
  );
  if (!res.ok) throw new Error("Could not load PDF page (check document permissions)");
  const totalPages = Number(res.headers.get("X-Page-Count") || 0) || null;
  const blob = await res.blob();
  return { url: URL.createObjectURL(blob), totalPages };
}

export async function openRawPdf({ docId, versionId }) {
  const res = await rawFetch(`/api/documents/${docId}/file${versionQuery({ version_id: versionId })}`);
  if (!res.ok) throw new Error("You do not have permission to open this PDF");
  const url = URL.createObjectURL(await res.blob());
  window.open(url, "_blank", "noopener,noreferrer");
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

// Live ingestion progress. EventSource sends the session cookie and reconnects by itself;
// every (re)connect starts with a snapshot, so missed events are recovered.
export function subscribeIngestion({ onSnapshot, onProgress, onClosed }) {
  const es = new EventSource("/api/admin/ingestion/events");
  es.addEventListener("snapshot", (e) => onSnapshot(JSON.parse(e.data).jobs || []));
  es.addEventListener("progress", (e) => onProgress(JSON.parse(e.data)));
  es.addEventListener("close", () => {
    es.close();
    onClosed?.();
  });
  return () => es.close();
}
