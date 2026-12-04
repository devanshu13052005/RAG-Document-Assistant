import React, { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Calendar, ChevronDown, ChevronUp, FileText, Send, ThumbsDown, ThumbsUp } from "lucide-react";
import { apiFetch, streamChat } from "../api";

const STARTER_PROMPTS = [
  "What is the latest retention money rule under clause 4.12.3?",
  "What is the DBM laying temperature and bitumen grade?",
  "What is the quality test frequency for WMM?",
  "What does clause 13.3 say?",
  "What is the speed limit in active work zones?",
  "How often must the Hot Mix Plant be calibrated? (OCR)",
];

export default function ChatView({
  conversationId,
  onConversationCreated,
  onOpenCitation,
}) {
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [asOnDate, setAsOnDate] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [openPassagesId, setOpenPassagesId] = useState(null);
  const [feedbackDraft, setFeedbackDraft] = useState({}); // { [msgId]: { rating, comment, open, saved } }
  const bottomRef = useRef(null);

  useEffect(() => {
    if (!conversationId) {
      setMessages([]);
      return;
    }
    apiFetch(`/api/conversations/${conversationId}/messages`)
      .then((data) => setMessages(data.messages || []))
      .catch(() => setMessages([]));
  }, [conversationId]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  async function sendMessage(textOverride) {
    const question = (textOverride ?? input).trim();
    if (!question || streaming) return;

    setInput("");
    setStreaming(true);

    const tempAssistantId = `temp-${Date.now()}`;
    setMessages((prev) => [
      ...prev,
      { id: `u-${Date.now()}`, role: "user", content: question },
      { id: tempAssistantId, role: "assistant", content: "", citations: [], retrieved_passages: [] },
    ]);

    try {
      await streamChat({
        message: question,
        conversationId,
        asOnDate: asOnDate || null,
        onToken: (tok) => {
          setMessages((prev) =>
            prev.map((m) => (m.id === tempAssistantId ? { ...m, content: m.content + tok } : m))
          );
        },
        onDone: (meta) => {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === tempAssistantId
                ? {
                    ...m,
                    id: meta.message_id,
                    citations: meta.citations || [],
                    retrieved_passages: meta.retrieved_passages || [],
                    latency_ms: meta.latency_ms,
                    cost_usd: meta.cost_usd,
                    prompt_tokens: meta.prompt_tokens,
                    completion_tokens: meta.completion_tokens,
                  }
                : m
            )
          );
          if (!conversationId && meta.conversation_id) {
            onConversationCreated(meta.conversation_id);
          }
        },
      });
    } catch (err) {
      setMessages((prev) =>
        prev.map((m) =>
          m.id === tempAssistantId ? { ...m, content: `Error: ${err.message}` } : m
        )
      );
    } finally {
      setStreaming(false);
    }
  }

  async function saveFeedback(messageId, rating, comment) {
    try {
      await apiFetch("/api/feedback", {
        method: "POST",
        body: { message_id: messageId, rating, comment: comment || "" },
      });
      setFeedbackDraft((prev) => ({
        ...prev,
        [messageId]: { rating, comment: comment || "", open: false, saved: true },
      }));
    } catch (err) {
      alert(err.message);
    }
  }

  return (
    <div className="flex-1 flex flex-col h-full bg-slate-50">
      {/* Top bar with "As on" date filter */}
      <header className="px-6 py-3 bg-white border-b border-slate-200 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-base font-semibold text-slate-900">Project Document Assistant</h1>
          <p className="text-xs text-slate-500">
            Answers strictly from accessible PDFs with page-level citations and latest amended rules.
          </p>
        </div>

        <div className="flex items-center gap-2 text-xs">
          <Calendar className="w-4 h-4 text-slate-500" />
          <label className="text-slate-600 font-medium">As on date:</label>
          <input
            type="date"
            value={asOnDate}
            onChange={(e) => setAsOnDate(e.target.value)}
            className="border border-slate-300 rounded-md px-2 py-1 text-xs bg-white"
          />
          {asOnDate && (
            <button
              onClick={() => setAsOnDate("")}
              className="text-slate-500 hover:text-slate-800 underline"
            >
              Reset
            </button>
          )}
        </div>
      </header>

      {/* Messages area */}
      <div className="flex-1 overflow-y-auto px-6 py-5 space-y-5">
        {messages.length === 0 ? (
          <div className="max-w-2xl mx-auto mt-10 text-center">
            <h2 className="text-lg font-semibold text-slate-800">Ask anything about NH-48 project documents</h2>
            <p className="text-sm text-slate-500 mt-1">
              Try a sample question below, or switch users in the sidebar to verify package access control.
            </p>
            <div className="grid sm:grid-cols-2 gap-2.5 mt-6 text-left">
              {STARTER_PROMPTS.map((q) => (
                <button
                  key={q}
                  onClick={() => sendMessage(q)}
                  className="p-3 rounded-lg bg-white border border-slate-200 hover:border-amber-400 hover:shadow-sm text-xs text-slate-700 transition"
                >
                  {q}
                </button>
              ))}
            </div>
          </div>
        ) : (
          messages.map((m) => {
            const fb = feedbackDraft[m.id] || {
              rating: m.feedback_rating || null,
              comment: m.feedback_comment || "",
              open: false,
              saved: Boolean(m.feedback_rating),
            };
            const isNumericId = typeof m.id === "number";

            return (
              <div
                key={m.id}
                className={`max-w-3xl ${m.role === "user" ? "ml-auto" : "mr-auto"}`}
              >
                <div
                  className={`rounded-xl px-4 py-3 text-sm ${
                    m.role === "user"
                      ? "bg-slate-900 text-white"
                      : "bg-white border border-slate-200 text-slate-800 shadow-sm"
                  }`}
                >
                  {m.role === "user" ? (
                    <p className="whitespace-pre-wrap">{m.content}</p>
                  ) : (
                    <div className="markdown-body">
                      {m.content ? (
                        <ReactMarkdown remarkPlugins={[remarkGfm]}>{m.content}</ReactMarkdown>
                      ) : (
                        <span className="text-slate-400 italic">Searching project documents...</span>
                      )}
                    </div>
                  )}

                  {/* Clickable verified citations */}
                  {m.role === "assistant" && m.citations && m.citations.length > 0 && (
                    <div className="mt-3 pt-2.5 border-t border-slate-100">
                      <div className="text-[11px] font-semibold uppercase tracking-wide text-slate-500 mb-1.5">
                        Citations (click to open highlighted PDF page)
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {m.citations.map((c, idx) => (
                          <button
                            key={`${c.doc_id}-${c.page_number}-${idx}`}
                            onClick={() => onOpenCitation(c)}
                            title={c.heading_path || c.label}
                            className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-amber-50 border border-amber-300 text-amber-900 hover:bg-amber-100 text-xs font-medium transition"
                          >
                            <FileText className="w-3.5 h-3.5" />
                            [{c.label}]
                          </button>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Retrieved passages & feedback bar */}
                  {m.role === "assistant" && isNumericId && (
                    <div className="mt-3 pt-2 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500">
                      <div className="flex items-center gap-3">
                        {m.retrieved_passages?.length > 0 && (
                          <button
                            onClick={() => setOpenPassagesId(openPassagesId === m.id ? null : m.id)}
                            className="inline-flex items-center gap-1 hover:text-slate-800"
                          >
                            {openPassagesId === m.id ? (
                              <ChevronUp className="w-3.5 h-3.5" />
                            ) : (
                              <ChevronDown className="w-3.5 h-3.5" />
                            )}
                            {m.retrieved_passages.length} retrieved passages
                          </button>
                        )}
                        {m.latency_ms ? <span>{m.latency_ms} ms</span> : null}
                        {m.prompt_tokens ? (
                          <span title="prompt + completion tokens">
                            {m.prompt_tokens + (m.completion_tokens || 0)} tokens
                          </span>
                        ) : null}
                        {m.cost_usd ? <span>${Number(m.cost_usd).toFixed(5)}</span> : null}
                      </div>

                      <div className="flex items-center gap-1.5">
                        <button
                          onClick={() =>
                            setFeedbackDraft((prev) => ({
                              ...prev,
                              [m.id]: { ...fb, rating: "up", open: true },
                            }))
                          }
                          className={`p-1 rounded hover:bg-slate-100 ${
                            fb.rating === "up" ? "text-emerald-600" : "text-slate-400"
                          }`}
                          title="Helpful answer"
                        >
                          <ThumbsUp className="w-3.5 h-3.5" />
                        </button>
                        <button
                          onClick={() =>
                            setFeedbackDraft((prev) => ({
                              ...prev,
                              [m.id]: { ...fb, rating: "down", open: true },
                            }))
                          }
                          className={`p-1 rounded hover:bg-slate-100 ${
                            fb.rating === "down" ? "text-rose-600" : "text-slate-400"
                          }`}
                          title="Incorrect or unhelpful"
                        >
                          <ThumbsDown className="w-3.5 h-3.5" />
                        </button>
                        {fb.saved && <span className="text-[11px] text-emerald-600">Saved</span>}
                      </div>
                    </div>
                  )}

                  {/* Optional feedback comment box */}
                  {m.role === "assistant" && isNumericId && fb.open && (
                    <div className="mt-2 flex gap-2 items-center">
                      <input
                        type="text"
                        placeholder="Optional comment for admin..."
                        value={fb.comment}
                        onChange={(e) =>
                          setFeedbackDraft((prev) => ({
                            ...prev,
                            [m.id]: { ...fb, comment: e.target.value },
                          }))
                        }
                        className="flex-1 border border-slate-300 rounded px-2.5 py-1 text-xs"
                      />
                      <button
                        onClick={() => saveFeedback(m.id, fb.rating, fb.comment)}
                        className="px-2.5 py-1 rounded bg-slate-900 text-white text-xs hover:bg-slate-700"
                      >
                        Submit
                      </button>
                    </div>
                  )}

                  {/* Expandable retrieved passages */}
                  {m.role === "assistant" && openPassagesId === m.id && m.retrieved_passages && (
                    <div className="mt-3 space-y-2">
                      {m.retrieved_passages.map((p) => (
                        <div
                          key={p.chunk_id}
                          className="p-2.5 rounded-lg bg-slate-50 border border-slate-200 text-xs"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2 mb-1">
                            <button
                              onClick={() =>
                                onOpenCitation({
                                  doc_id: p.doc_id,
                                  doc_title: p.doc_title,
                                  page_number: p.page_number,
                                  chunk_id: p.chunk_id,
                                  version_id: p.version_id,
                                  heading_path: p.heading_path,
                                  snippet: p.content,
                                })
                              }
                              className="font-semibold text-amber-800 hover:underline"
                            >
                              {p.doc_title} — p. {p.page_number}
                            </button>
                            <div className="flex items-center gap-1.5">
                              {p.is_latest_amendment && (
                                <span className="px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-800 font-medium">
                                  Latest Rule
                                </span>
                              )}
                              {p.is_superseded && (
                                <span className="px-1.5 py-0.5 rounded bg-rose-100 text-rose-800">
                                  Superseded
                                </span>
                              )}
                              {p.disagrees_with?.length > 0 && (
                                <span className="px-1.5 py-0.5 rounded bg-amber-100 text-amber-900 font-medium">
                                  Conflict (Same Rank)
                                </span>
                              )}
                              <span className="px-1.5 py-0.5 rounded bg-slate-200 text-slate-700">
                                {p.effective_date} | {p.chunk_type} | {p.package} | score {p.score}
                              </span>
                            </div>
                          </div>
                          {(p.heading_path || p.expanded || p.part_count > 1) && (
                            <div className="text-[11px] text-slate-500 mb-1">
                              {p.heading_path}
                              {p.part_count > 1 ? ` · part ${p.part_no} of ${p.part_count}` : ""}
                              {p.expanded ? " · added for context" : ""}
                            </div>
                          )}
                          <p className="text-slate-600 whitespace-pre-wrap line-clamp-4">{p.content}</p>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            );
          })
        )}
        <div ref={bottomRef} />
      </div>

      {/* Input box */}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          sendMessage();
        }}
        className="p-4 bg-white border-t border-slate-200"
      >
        <div className="max-w-3xl mx-auto flex gap-2">
          <input
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder='Ask a question or follow-up (e.g. "and for DBM?")...'
            disabled={streaming}
            className="flex-1 border border-slate-300 rounded-lg px-3.5 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-amber-400"
          />
          <button
            type="submit"
            disabled={streaming || !input.trim()}
            className="px-4 py-2.5 rounded-lg bg-slate-900 hover:bg-slate-800 text-white text-sm font-medium inline-flex items-center gap-1.5 disabled:opacity-40"
          >
            <Send className="w-4 h-4" /> Send
          </button>
        </div>
      </form>
    </div>
  );
}
