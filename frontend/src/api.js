// Thin fetch wrapper that attaches the active demo user header (X-User)

export async function apiFetch(path, { username = "headoffice", method = "GET", body, headers = {} } = {}) {
  const opts = {
    method,
    headers: {
      "X-User": username,
      ...headers,
    },
  };
  if (body instanceof FormData) {
    opts.body = body;
  } else if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }

  const res = await fetch(path, opts);
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const err = await res.json();
      detail = err.detail || detail;
    } catch {
      // ignore parse errors
    }
    throw new Error(detail);
  }
  return res.json();
}

export async function streamChat({ username, message, conversationId, asOnDate, onToken, onDone }) {
  const res = await fetch("/api/chat/stream", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-User": username,
    },
    body: JSON.stringify({
      message,
      conversation_id: conversationId || null,
      as_on_date: asOnDate || null,
    }),
  });

  if (!res.ok) {
    throw new Error(`Chat request failed (${res.status})`);
  }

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
      if (payload.type === "token") {
        onToken(payload.text);
      } else if (payload.type === "done") {
        onDone(payload);
      }
    }
  }
}

export async function fetchPageImageUrl({ username, docId, pageNumber, chunkId }) {
  const qs = chunkId ? `?chunk_id=${chunkId}` : "";
  const res = await fetch(`/api/documents/${docId}/page/${pageNumber}${qs}`, {
    headers: { "X-User": username },
  });
  if (!res.ok) {
    throw new Error("Could not load PDF page (check package permissions)");
  }
  const totalPages = Number(res.headers.get("X-Page-Count") || 0) || null;
  const blob = await res.blob();
  return { url: URL.createObjectURL(blob), totalPages };
}

export async function openRawPdf({ username, docId }) {
  const res = await fetch(`/api/documents/${docId}/file`, {
    headers: { "X-User": username },
  });
  if (!res.ok) {
    throw new Error("You do not have permission to open this PDF");
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  window.open(url, "_blank", "noopener,noreferrer");
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}
