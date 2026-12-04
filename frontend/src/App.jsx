import React, { useEffect, useState } from "react";
import { apiFetch, auth, setSessionEndedHandler } from "./api";
import Sidebar from "./components/Sidebar";
import ChatView from "./components/ChatView";
import AdminDocuments from "./components/AdminDocuments";
import AdminFeedback from "./components/AdminFeedback";
import AdminUsers from "./components/AdminUsers";
import PdfViewerModal from "./components/PdfViewerModal";
import { ChangePasswordPage, LoginPage } from "./components/Login";

export default function App() {
  const [user, setUser] = useState(null);
  const [checking, setChecking] = useState(true);
  const [activeTab, setActiveTab] = useState("chat");
  const [conversations, setConversations] = useState([]);
  const [activeConvId, setActiveConvId] = useState(null);
  const [activeCitation, setActiveCitation] = useState(null);

  useEffect(() => {
    setSessionEndedHandler(() => setUser(null));
    auth
      .me()
      .then(({ user: u }) => setUser(u))
      .catch(() => setUser(null))
      .finally(() => setChecking(false));
  }, []);

  async function loadConversations() {
    try {
      const data = await apiFetch("/api/conversations");
      setConversations(data.conversations || []);
    } catch {
      setConversations([]);
    }
  }

  useEffect(() => {
    setActiveConvId(null);
    setActiveCitation(null);
    setActiveTab("chat");
    if (user && !user.must_change_password) loadConversations();
  }, [user?.id, user?.must_change_password]);

  async function logout() {
    try {
      await auth.logout();
    } finally {
      setUser(null);
    }
  }

  if (checking) return <div className="h-screen flex items-center justify-center text-sm text-slate-500">Loading...</div>;
  if (!user) return <LoginPage onLoggedIn={setUser} />;
  if (user.must_change_password) return <ChangePasswordPage user={user} onChanged={setUser} onLogout={logout} />;

  const isAdmin = user.role === "admin";

  return (
    <div className="h-screen flex overflow-hidden bg-slate-50">
      <Sidebar
        currentUser={user}
        onLogout={logout}
        activeTab={activeTab}
        onSelectTab={setActiveTab}
        conversations={conversations}
        activeConvId={activeConvId}
        onSelectConv={setActiveConvId}
        onNewChat={() => {
          setActiveTab("chat");
          setActiveConvId(null);
        }}
      />

      <main className="flex-1 flex flex-col overflow-hidden">
        {activeTab === "chat" && (
          <ChatView
            conversationId={activeConvId}
            onConversationCreated={(id) => {
              setActiveConvId(id);
              loadConversations();
            }}
            onOpenCitation={setActiveCitation}
          />
        )}
        {activeTab === "documents" && <AdminDocuments isAdmin={isAdmin} onPreviewDoc={setActiveCitation} />}
        {activeTab === "users" && isAdmin && <AdminUsers currentUser={user} />}
        {activeTab === "feedback" && isAdmin && <AdminFeedback />}
      </main>

      <PdfViewerModal citation={activeCitation} onClose={() => setActiveCitation(null)} />
    </div>
  );
}
