import React from "react";
import { BarChart3, FileText, MessageSquare, Plus, ShieldCheck } from "lucide-react";

export default function Sidebar({
  users,
  currentUser,
  onSelectUser,
  activeTab,
  onSelectTab,
  conversations,
  activeConvId,
  onSelectConv,
  onNewChat,
}) {
  const pkgLabel = currentUser?.packages?.includes("*")
    ? "All Packages"
    : (currentUser?.packages || []).join(", ");

  return (
    <aside className="w-72 bg-slate-900 text-slate-100 flex flex-col border-r border-slate-800 shrink-0">
      <div className="p-4 border-b border-slate-800">
        <div className="flex items-center gap-2 font-semibold text-base tracking-tight">
          <ShieldCheck className="w-5 h-5 text-amber-400" />
          <span>RoadDoc RAG</span>
        </div>
        <p className="text-xs text-slate-400 mt-1">Cited Project Document Assistant</p>
      </div>

      {/* Role / User switcher */}
      <div className="p-3 border-b border-slate-800 bg-slate-900/60">
        <label className="block text-[11px] uppercase tracking-wider text-slate-400 mb-1.5">
          Active User (Access Control)
        </label>
        <select
          className="w-full bg-slate-800 border border-slate-700 rounded-md px-2.5 py-1.5 text-sm text-slate-100 focus:outline-none focus:ring-1 focus:ring-amber-400"
          value={currentUser?.username || ""}
          onChange={(e) => onSelectUser(e.target.value)}
        >
          {users.map((u) => (
            <option key={u.username} value={u.username}>
              {u.name}
            </option>
          ))}
        </select>
        {currentUser && (
          <div className="mt-2 flex items-center justify-between text-xs">
            <span className="px-2 py-0.5 rounded bg-slate-800 text-slate-300 capitalize">
              {currentUser.role.replace("_", " ")}
            </span>
            <span className="px-2 py-0.5 rounded bg-amber-500/15 text-amber-300 font-medium">
              {pkgLabel}
            </span>
          </div>
        )}
      </div>

      {/* Navigation */}
      <nav className="p-2 space-y-1 border-b border-slate-800">
        <button
          onClick={() => onSelectTab("chat")}
          className={`w-full flex items-center gap-2.5 px-3 py-2 rounded-md text-sm transition ${
            activeTab === "chat" ? "bg-amber-500 text-slate-950 font-medium" : "text-slate-300 hover:bg-slate-800"
          }`}
        >
          <MessageSquare className="w-4 h-4" />
          Chat Assistant
        </button>

        <button
          onClick={() => onSelectTab("documents")}
          className={`w-full flex items-center gap-2.5 px-3 py-2 rounded-md text-sm transition ${
            activeTab === "documents"
              ? "bg-amber-500 text-slate-950 font-medium"
              : "text-slate-300 hover:bg-slate-800"
          }`}
        >
          <FileText className="w-4 h-4" />
          {currentUser?.role === "admin" ? "Manage Documents" : "Accessible Documents"}
        </button>

        {currentUser?.role === "admin" && (
          <button
            onClick={() => onSelectTab("feedback")}
            className={`w-full flex items-center gap-2.5 px-3 py-2 rounded-md text-sm transition ${
              activeTab === "feedback"
                ? "bg-amber-500 text-slate-950 font-medium"
                : "text-slate-300 hover:bg-slate-800"
            }`}
          >
            <BarChart3 className="w-4 h-4" />
            Feedback & Metrics
          </button>
        )}
      </nav>

      {/* Conversation list */}
      <div className="p-3 flex-1 overflow-y-auto">
        <div className="flex items-center justify-between mb-2">
          <span className="text-[11px] uppercase tracking-wider text-slate-400">Conversations</span>
          <button
            onClick={onNewChat}
            className="flex items-center gap-1 text-xs px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-200"
          >
            <Plus className="w-3.5 h-3.5" /> New
          </button>
        </div>

        {conversations.length === 0 ? (
          <p className="text-xs text-slate-500 py-2">No chats yet for this user.</p>
        ) : (
          <div className="space-y-1">
            {conversations.map((c) => (
              <button
                key={c.id}
                onClick={() => {
                  onSelectTab("chat");
                  onSelectConv(c.id);
                }}
                className={`w-full text-left px-2.5 py-2 rounded text-xs truncate transition ${
                  activeConvId === c.id && activeTab === "chat"
                    ? "bg-slate-800 text-amber-300 font-medium"
                    : "text-slate-300 hover:bg-slate-800/70"
                }`}
                title={c.title}
              >
                {c.title}
              </button>
            ))}
          </div>
        )}
      </div>
    </aside>
  );
}
