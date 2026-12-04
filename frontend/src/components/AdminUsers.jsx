import React, { useCallback, useEffect, useState } from "react";
import { UserPlus } from "lucide-react";
import { apiFetch } from "../api";

const ROLES = ["admin", "head_office", "engineer"];

export default function AdminUsers({ currentUser }) {
  const [users, setUsers] = useState([]);
  const [packages, setPackages] = useState([]);
  const [error, setError] = useState("");
  const [form, setForm] = useState({ username: "", display_name: "", role: "engineer", password: "", packages: [] });

  const load = useCallback(async () => {
    try {
      const [u, p] = await Promise.all([apiFetch("/api/admin/users"), apiFetch("/api/packages")]);
      setUsers(u.users || []);
      setPackages(p.packages || []);
      setError("");
    } catch (err) {
      setError(err.message);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function run(fn) {
    try {
      await fn();
      await load();
    } catch (err) {
      setError(err.message);
    }
  }

  function togglePkg(list, code) {
    return list.includes(code) ? list.filter((c) => c !== code) : [...list, code];
  }

  const input = "border border-slate-300 rounded px-2 py-1.5";

  return (
    <div className="flex-1 overflow-y-auto p-6 space-y-6 text-xs">
      <div>
        <h1 className="text-lg font-semibold text-slate-900">Users & Access</h1>
        <p className="text-slate-500 mt-0.5">
          Roles: admin and head office see every document; engineers see documents for all packages, their assigned
          packages, and documents granted to them. Changes apply on the user's next request.
        </p>
      </div>
      {error && <div className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-rose-700">{error}</div>}

      <form
        onSubmit={(e) => {
          e.preventDefault();
          run(async () => {
            await apiFetch("/api/admin/users", { method: "POST", body: form });
            setForm({ username: "", display_name: "", role: "engineer", password: "", packages: [] });
          });
        }}
        className="bg-white rounded-xl border border-slate-200 p-4 shadow-sm space-y-3"
      >
        <div className="text-sm font-semibold text-slate-800 flex items-center gap-2">
          <UserPlus className="w-4 h-4 text-amber-600" /> New user
        </div>
        <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-3">
          <input className={input} placeholder="username" required pattern="[A-Za-z0-9_.\-]{3,64}" value={form.username}
            onChange={(e) => setForm({ ...form, username: e.target.value })} />
          <input className={input} placeholder="Display name" required value={form.display_name}
            onChange={(e) => setForm({ ...form, display_name: e.target.value })} />
          <select className={`${input} bg-white`} value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}>
            {ROLES.map((r) => <option key={r} value={r}>{r.replace("_", " ")}</option>)}
          </select>
          <input className={input} type="password" placeholder="Temporary password (10+)" minLength={10} required
            value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
        </div>
        {form.role === "engineer" && (
          <div className="flex gap-3">
            {packages.map((p) => (
              <label key={p.code} className="inline-flex items-center gap-1">
                <input type="checkbox" checked={form.packages.includes(p.code)}
                  onChange={() => setForm({ ...form, packages: togglePkg(form.packages, p.code) })} />
                {p.code}
              </label>
            ))}
          </div>
        )}
        <button className="px-4 py-1.5 rounded-md bg-slate-900 text-white font-medium">Create user</button>
        <p className="text-slate-400">The user must change the temporary password at first sign-in.</p>
      </form>

      <div className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
        <table className="w-full text-left">
          <thead className="bg-slate-50 border-b border-slate-200 text-slate-600 uppercase text-[11px]">
            <tr>
              <th className="px-4 py-2.5">User</th>
              <th className="px-3 py-2.5">Role</th>
              <th className="px-3 py-2.5">Packages</th>
              <th className="px-3 py-2.5">Status</th>
              <th className="px-3 py-2.5">Last sign-in</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {users.map((u) => {
              const self = u.id === currentUser.id;
              return (
                <tr key={u.id}>
                  <td className="px-4 py-2.5">
                    <div className="font-medium text-slate-900">{u.display_name}</div>
                    <div className="text-slate-400">@{u.username}</div>
                  </td>
                  <td className="px-3 py-2.5">
                    <select disabled={self} value={u.role} className={`${input} bg-white`}
                      onChange={(e) => run(() => apiFetch(`/api/admin/users/${u.id}`, { method: "PATCH", body: { role: e.target.value } }))}>
                      {ROLES.map((r) => <option key={r} value={r}>{r.replace("_", " ")}</option>)}
                    </select>
                  </td>
                  <td className="px-3 py-2.5">
                    {u.role === "engineer" ? (
                      <div className="flex gap-2">
                        {packages.map((p) => (
                          <label key={p.code} className="inline-flex items-center gap-1">
                            <input type="checkbox" checked={u.packages.includes(p.code)}
                              onChange={() => run(() => apiFetch(`/api/admin/users/${u.id}/packages`, {
                                method: "PUT", body: { packages: togglePkg(u.packages, p.code) } }))} />
                            {p.code}
                          </label>
                        ))}
                      </div>
                    ) : (
                      <span className="text-slate-400">all (role)</span>
                    )}
                  </td>
                  <td className="px-3 py-2.5">
                    <button disabled={self}
                      onClick={() => run(() => apiFetch(`/api/admin/users/${u.id}`, { method: "PATCH", body: { is_active: !u.is_active } }))}
                      className={`px-2 py-0.5 rounded-full font-medium disabled:opacity-60 ${
                        u.is_active ? "bg-emerald-100 text-emerald-800" : "bg-slate-200 text-slate-600"}`}>
                      {u.is_active ? "Active" : "Disabled"}
                    </button>
                  </td>
                  <td className="px-3 py-2.5 text-slate-500">{u.last_login_at ? new Date(u.last_login_at).toLocaleString() : "never"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
