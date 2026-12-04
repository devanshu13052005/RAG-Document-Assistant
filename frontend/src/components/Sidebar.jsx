import React from "react";
import { BarChart3, FileText, LogOut, MessageSquare, Plus, ShieldCheck, Users } from "lucide-react";

export default function Sidebar({
  currentUser,
  onLogout,
  activeTab,
  onSelectTab,
  conversations,
  activeConvId,
  onSelectConv,
  onNewChat,
}) {
  const pkgLabel = ["admin", "head_office"].includes(currentUser?.role)
    ? "All Packages"
    : (currentUser?.packages || []).join(", ") || "No packages";

  return (
    <aside className="w-72 bg-slate-900 text-slate-100 flex flex-col border-r border-slate-800 shrink-0">
      <div className="p-4 border-b border-slate-800">
        <div className="flex items-center gap-2 font-semibold text-base tracking-tight">
          <ShieldCheck className="w-5 h-5 text-amber-400" />
          <span>RoadDoc RAG</span>
        </div>
        <p className="text-xs text-slate-400 mt-1">Cited Project Document Assistant</p>
      </div>

      {/* Signed-in user */}
      <div className="p-3 border-b border-slate-800 bg-slate-900/60">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <div className="text-sm font-medium text-slate-100 truncate">{currentUser?.display_name}</div>
            <div className="text-[11px] text-slate-400 truncate">@{currentUser?.username}</div>
          </div>
          <button
            onClick={onLogout}
            title="Sign out"
            className="p-1.5 rounded bg-slate-800 hover:bg-slate-700 text-slate-300"
          >
            <LogOut className="w-3.5 h-3.5" />
          </button>
        </div>
        {currentUser && (
          <div className="mt-2 flex items-center justify-between text-xs">
            <span className="px-2 py-0.5 rounded bg-slate-800 text-slate-300 capitalize">
              {currentUser.role.replace("_", " ")}
            </span>
            <span className="px-2 py-0.5 rounded bg-amber-500/15 text-amber-300 font-medium">{pkgLabel}</span>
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
            onClick={() => onSelectTab("users")}
            className={`w-full flex items-center gap-2.5 px-3 py-2 rounded-md text-sm transition ${
              activeTab === "users" ? "bg-amber-500 text-slate-950 font-medium" : "text-slate-300 hover:bg-slate-800"
            }`}
          >
            <Users className="w-4 h-4" />
            Users & Access
          </button>
        )}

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
