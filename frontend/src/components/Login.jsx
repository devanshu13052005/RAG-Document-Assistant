import React, { useState } from "react";
import { KeyRound, ShieldCheck } from "lucide-react";
import { auth } from "../api";

function Shell({ title, children }) {
  return (
    <div className="h-screen flex items-center justify-center bg-slate-900 p-4">
      <div className="w-full max-w-sm bg-white rounded-xl shadow-xl p-6 space-y-4">
        <div className="flex items-center gap-2 font-semibold text-slate-900">
          <ShieldCheck className="w-5 h-5 text-amber-500" /> RoadDoc RAG
        </div>
        <h1 className="text-sm font-medium text-slate-700">{title}</h1>
        {children}
      </div>
    </div>
  );
}

const inputCls = "w-full border border-slate-300 rounded px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-amber-500";

export function LoginPage({ onLoggedIn }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const { user } = await auth.login(username.trim(), password);
      onLoggedIn(user);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Shell title="Sign in">
      <form onSubmit={submit} className="space-y-3">
        <input className={inputCls} placeholder="Username" autoComplete="username" value={username}
          onChange={(e) => setUsername(e.target.value)} required />
        <input className={inputCls} placeholder="Password" type="password" autoComplete="current-password"
          value={password} onChange={(e) => setPassword(e.target.value)} required />
        {error && <div className="text-xs text-rose-700 bg-rose-50 border border-rose-200 rounded p-2">{error}</div>}
        <button disabled={busy} className="w-full py-2 rounded bg-slate-900 text-white text-sm font-medium disabled:opacity-50">
          {busy ? "Signing in..." : "Sign in"}
        </button>
      </form>
    </Shell>
  );
}

export function ChangePasswordPage({ user, onChanged, onLogout }) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState("");

  async function submit(e) {
    e.preventDefault();
    if (next !== confirm) return setError("Passwords do not match");
    try {
      await auth.changePassword(current, next);
      const { user: fresh } = await auth.me();
      onChanged(fresh);
    } catch (err) {
      setError(err.message);
    }
  }

  return (
    <Shell title={`Set a new password for ${user.username}`}>
      <form onSubmit={submit} className="space-y-3">
        <input className={inputCls} type="password" placeholder="Current password" value={current}
          onChange={(e) => setCurrent(e.target.value)} required />
        <input className={inputCls} type="password" placeholder="New password (10+ characters)" minLength={10}
          value={next} onChange={(e) => setNext(e.target.value)} required />
        <input className={inputCls} type="password" placeholder="Repeat new password" value={confirm}
          onChange={(e) => setConfirm(e.target.value)} required />
        {error && <div className="text-xs text-rose-700 bg-rose-50 border border-rose-200 rounded p-2">{error}</div>}
        <button className="w-full py-2 rounded bg-slate-900 text-white text-sm font-medium inline-flex items-center justify-center gap-2">
          <KeyRound className="w-4 h-4" /> Change password
        </button>
        <button type="button" onClick={onLogout} className="w-full text-xs text-slate-500 hover:underline">Sign out</button>
      </form>
    </Shell>
  );
}
