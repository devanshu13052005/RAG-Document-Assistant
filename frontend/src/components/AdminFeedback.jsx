import React, { useEffect, useState } from "react";
import { ThumbsDown, ThumbsUp } from "lucide-react";
import { apiFetch } from "../api";

export default function AdminFeedback() {
  const [stats, setStats] = useState(null);
  const [feedback, setFeedback] = useState([]);
  const [error, setError] = useState("");

  useEffect(() => {
    Promise.all([
      apiFetch("/api/admin/stats"),
      apiFetch("/api/admin/feedback"),
    ])
      .then(([s, f]) => {
        setStats(s);
        setFeedback(f.feedback || []);
        setError("");
      })
      .catch((err) => setError(err.message));
  }, []);

  return (
    <div className="flex-1 overflow-y-auto p-6 space-y-6">
      <div>
        <h1 className="text-lg font-semibold text-slate-900">Feedback & Usage Metrics</h1>
        <p className="text-xs text-slate-500 mt-0.5">
          Active models, time and cost per answer, and engineer feedback. Costs are estimates from provider token
          counts and list prices.
        </p>
      </div>

      {error && (
        <div className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-700">{error}</div>
      )}

      {stats && (
        <>
          <div className="grid sm:grid-cols-3 lg:grid-cols-6 gap-4">
            <Card label="Active LLM" value={stats.llm_model} sub={`Provider: ${stats.llm_provider}`} small />
            <Card label="Embeddings" value={stats.embedding_model} small />
            <Card label="Total answers" value={stats.total_answers} />
            <Card label="Avg / p95 time" value={`${stats.avg_latency_ms} ms`} sub={`p95 ${stats.p95_latency_ms} ms`} />
            <Card label="Tokens" value={(stats.prompt_tokens + stats.completion_tokens).toLocaleString()}
              sub={`${stats.prompt_tokens.toLocaleString()} in / ${stats.completion_tokens.toLocaleString()} out`} />
            <Card label="Total cost" value={`$${stats.total_cost_usd.toFixed(4)}`} sub={`avg $${stats.avg_cost_usd.toFixed(5)} / answer`} />
          </div>

          <div className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
            <div className="px-4 py-3 border-b border-slate-200 text-sm font-semibold text-slate-800">Recent answers</div>
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-slate-500 uppercase text-[11px]">
                <tr>
                  <th className="px-4 py-2">Question</th>
                  <th className="px-3 py-2">Model</th>
                  <th className="px-3 py-2 text-right">Time</th>
                  <th className="px-3 py-2 text-right">Tokens</th>
                  <th className="px-4 py-2 text-right">Cost</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {stats.recent_answers.map((r) => (
                  <tr key={r.id}>
                    <td className="px-4 py-2 max-w-md truncate" title={r.question}>{r.question}</td>
                    <td className="px-3 py-2 text-slate-500">{r.llm_model}</td>
                    <td className="px-3 py-2 text-right">{r.latency_ms} ms</td>
                    <td className="px-3 py-2 text-right">{(r.prompt_tokens || 0) + (r.completion_tokens || 0)}</td>
                    <td className="px-4 py-2 text-right">${(r.cost_usd || 0).toFixed(5)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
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

function Card({ label, value, sub, small }) {
  return (
    <div className="bg-white p-4 rounded-xl border border-slate-200">
      <div className="text-xs text-slate-500">{label}</div>
      <div className={`${small ? "text-sm break-all" : "text-xl"} font-semibold text-slate-900 mt-1`}>{value}</div>
      {sub && <div className="text-[11px] text-slate-400">{sub}</div>}
    </div>
  );
}
