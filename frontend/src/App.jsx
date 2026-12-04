import React, { useEffect, useState } from "react";
import { apiFetch } from "./api";
import Sidebar from "./components/Sidebar";
import ChatView from "./components/ChatView";
import AdminDocuments from "./components/AdminDocuments";
import AdminFeedback from "./components/AdminFeedback";
import PdfViewerModal from "./components/PdfViewerModal";

export default function App() {
  const [users, setUsers] = useState([]);
  const [username, setUsername] = useState("headoffice");
  const [activeTab, setActiveTab] = useState("chat");
  const [conversations, setConversations] = useState([]);
  const [activeConvId, setActiveConvId] = useState(null);
  const [activeCitation, setActiveCitation] = useState(null);

  useEffect(() => {
    apiFetch("/api/auth/users")
      .then((data) => setUsers(data.users || []))
      .catch(() => {});
  }, []);

  const currentUser = users.find((u) => u.username === username) || null;

  async function loadConversations(uname) {
    try {
      const data = await apiFetch("/api/conversations", { username: uname });
      setConversations(data.conversations || []);
    } catch {
      setConversations([]);
    }
  }

  useEffect(() => {
    loadConversations(username);
    setActiveConvId(null);
    setActiveCitation(null);
    if (activeTab === "feedback" && currentUser && currentUser.role !== "admin") {
      setActiveTab("chat");
    }
  }, [username]);

  return (
    <div className="h-screen flex overflow-hidden bg-slate-50">
      <Sidebar
        users={users}
        currentUser={currentUser}
        onSelectUser={(u) => setUsername(u)}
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
            username={username}
            conversationId={activeConvId}
            onConversationCreated={(id) => {
              setActiveConvId(id);
              loadConversations(username);
            }}
            onOpenCitation={setActiveCitation}
          />
        )}

        {activeTab === "documents" && (
          <AdminDocuments
            username={username}
            isAdmin={currentUser?.role === "admin"}
            onPreviewDoc={setActiveCitation}
          />
        )}

        {activeTab === "feedback" && currentUser?.role === "admin" && (
          <AdminFeedback username={username} />
        )}
      </main>

      <PdfViewerModal
        citation={activeCitation}
        username={username}
        onClose={() => setActiveCitation(null)}
      />
    </div>
  );
}
