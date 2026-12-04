import React, { useCallback, useEffect, useState } from "react";
import { Trash2, X } from "lucide-react";
import { apiFetch } from "../api";

export default function AccessDrawer({ doc, packages, onClose, onChanged }) {
  const [readers, setReaders] = useState([]);
  const [grants, setGrants] = useState([]);
  const [users, setUsers] = useState([]);
  const [pick, setPick] = useState("");
  const [pkg, setPkg] = useState(doc.package);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const [a, g, u] = await Promise.all([
        apiFetch(`/api/documents/${doc.id}/access`),
        apiFetch(`/api/documents/${doc.id}/grants`),
        apiFetch("/api/admin/users"),
      ]);
      setReaders(a.readers || []);
      setGrants(g.grants || []);
      setUsers(u.users || []);
      setError("");
    } catch (err) {
      setError(err.message);
    }
  }, [doc.id]);

  useEffect(() => {
    load();
  }, [load]);

  async function run(fn) {
    try {
      await fn();
      await load();
      onChanged();
    } catch (err) {
      setError(err.message);
    }
  }

  const readerIds = new Set(readers.map((r) => r.id));
  const grantable = users.filter((u) => u.is_active && !readerIds.has(u.id));

  return (
    <div className="fixed inset-0 z-40 bg-slate-950/40 flex justify-end" onClick={onClose}>
      <div className="w-full max-w-lg h-full bg-white shadow-2xl flex flex-col" onClick={(e) => e.stopPropagation()}>
        <div className="px-4 py-3 border-b border-slate-200 flex items-center justify-between">
          <h2 className="text-sm font-semibold text-slate-900">{doc.title}: access</h2>
          <button onClick={onClose} className="p-1.5 rounded hover:bg-slate-100"><X className="w-4 h-4" /></button>
        </div>
        <div className="flex-1 overflow-y-auto p-4 space-y-4 text-xs">
          {error && <div className="p-2 rounded bg-rose-50 border border-rose-200 text-rose-700">{error}</div>}

          <div className="p-3 rounded-lg border border-slate-200 space-y-2">
            <div className="font-semibold text-slate-800">Package</div>
            <div className="flex gap-2">
              <select value={pkg} onChange={(e) => setPkg(e.target.value)} className="border border-slate-300 rounded px-2 py-1.5 bg-white">
                <option value="all">All packages</option>
                {packages.map((p) => <option key={p.code} value={p.code}>{p.code}</option>)}
              </select>
              <button disabled={pkg === doc.package}
                onClick={() => run(() => apiFetch(`/api/documents/${doc.id}`, { method: "PATCH", body: { package: pkg } }))}
                className="px-3 py-1.5 rounded bg-slate-900 text-white disabled:opacity-40">Save</button>
            </div>
          </div>

          <div className="p-3 rounded-lg border border-slate-200 space-y-2">
            <div className="font-semibold text-slate-800">Individual grants</div>
            <p className="text-slate-500">Give one user access outside the package rule, e.g. a MoM shared with one engineer.</p>
            <div className="flex gap-2">
              <select value={pick} onChange={(e) => setPick(e.target.value)} className="flex-1 border border-slate-300 rounded px-2 py-1.5 bg-white">
                <option value="">-- choose a user without access --</option>
                {grantable.map((u) => <option key={u.id} value={u.id}>{u.display_name} (@{u.username})</option>)}
              </select>
              <button disabled={!pick}
                onClick={() => run(async () => {
                  await apiFetch(`/api/documents/${doc.id}/grants`, { method: "POST", body: { user_id: Number(pick) } });
                  setPick("");
                })}
                className="px-3 py-1.5 rounded bg-slate-900 text-white disabled:opacity-40">Grant</button>
            </div>
            {grants.map((g) => (
              <div key={g.user_id} className="flex items-center justify-between py-1">
                <span>{g.display_name} (@{g.username})</span>
                <button title="Revoke" onClick={() => run(() => apiFetch(`/api/documents/${doc.id}/grants/${g.user_id}`, { method: "DELETE" }))}
                  className="p-1 rounded hover:bg-rose-50 text-rose-600"><Trash2 className="w-3.5 h-3.5" /></button>
              </div>
            ))}
          </div>

          <div>
            <div className="font-semibold text-slate-800 mb-1">Who can read this document ({readers.length})</div>
            <table className="w-full">
              <tbody className="divide-y divide-slate-100">
                {readers.map((r) => (
                  <tr key={r.id}>
                    <td className="py-1">{r.display_name}</td>
                    <td className="py-1 text-slate-500 capitalize">{r.role.replace("_", " ")}</td>
                    <td className="py-1 text-slate-500">{r.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
}
