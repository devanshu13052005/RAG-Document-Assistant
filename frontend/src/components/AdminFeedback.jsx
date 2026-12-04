import React, { useEffect, useState } from "react";
import { ThumbsDown, ThumbsUp } from "lucide-react";
import { apiFetch } from "../api";

export default function AdminFeedback({ username }) {
  const [stats, setStats] = useState(null);
  const [feedback, setFeedback] = useState([]);
  const [error, setError] = useState("");

  useEffect(() => {
    Promise.all([
      apiFetch("/api/admin/stats", { username }),
      apiFetch("/api/admin/feedback", { username }),
    ])
      .then(([s, f]) => {
        setStats(s);
        setFeedback(f.feedback || []);
        setError("");
      })
      .catch((err) => setError(err.message));
  }, [username]);

  return (
    <div className="flex-1 overflow-y-auto p-6 space-y-6">
      <div>
        <h1 className="text-lg font-semibold text-slate-900">Feedback & Usage Metrics</h1>
        <p className="text-xs text-slate-500 mt-0.5">
          Monitor active LLM, answer latency, and engineer feedback.
        </p>
      </div>

      {error && (
        <div className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-700">{error}</div>
      )}

      {stats && (
        <div className="grid sm:grid-cols-3 gap-4">
          <div className="bg-white p-4 rounded-xl border border-slate-200">
            <div className="text-xs text-slate-500">Active LLM</div>
            <div className="text-sm font-semibold text-slate-900 mt-1">{stats.llm_model}</div>
            <div className="text-[11px] text-slate-400">Provider: {stats.llm_provider}</div>
          </div>
          <div className="bg-white p-4 rounded-xl border border-slate-200">
            <div className="text-xs text-slate-500">Total Answers</div>
            <div className="text-xl font-semibold text-slate-900 mt-1">{stats.total_answers}</div>
          </div>
          <div className="bg-white p-4 rounded-xl border border-slate-200">
            <div className="text-xs text-slate-500">Avg Latency</div>
            <div className="text-xl font-semibold text-slate-900 mt-1">{stats.avg_latency_ms} ms</div>
          </div>
        </div>
      )}

      <div className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
        <div className="px-4 py-3 border-b border-slate-200 text-sm font-semibold text-slate-800">
          User Feedback ({feedback.length})
        </div>
        {feedback.length === 0 ? (
          <div className="p-6 text-center text-xs text-slate-400">
            No feedback submitted yet. Use the thumbs up/down buttons in Chat to leave feedback.
          </div>
        ) : (
          <div className="divide-y divide-slate-100">
            {feedback.map((f) => (
              <div key={f.id} className="p-4 text-xs space-y-1.5">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    {f.rating === "up" ? (
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-800 font-medium">
                        <ThumbsUp className="w-3 h-3" /> Helpful
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-rose-100 text-rose-800 font-medium">
                        <ThumbsDown className="w-3 h-3" /> Needs work
                      </span>
                    )}
                    <span className="font-medium text-slate-800">{f.user_name}</span>
                  </div>
                  <span className="text-slate-400">{f.created_at}</span>
                </div>
                <div className="text-slate-900 font-medium">Q: {f.question}</div>
                <div className="text-slate-600 line-clamp-2">A: {f.answer}</div>
                {f.comment && (
                  <div className="p-2 rounded bg-amber-50 border border-amber-200 text-amber-900">
                    Comment: {f.comment}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
