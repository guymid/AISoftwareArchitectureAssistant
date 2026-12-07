import { Suspense } from "react";
import { ChatView } from "./ChatView";

export default function ChatPage() {
  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold tracking-tight">Chat</h1>
      <Suspense fallback={<p className="text-sm text-muted">Loading…</p>}>
        <ChatView />
      </Suspense>
    </div>
  );
}
