export function ConversationSkeleton() {
 return <>
  <span className="sr-only" role="status">正在恢复对话…</span>
  <div className="conversation-skeleton" aria-hidden="true">
   <div className="message user-message"><div className="skeleton-bubble"><span /></div></div>
   <div className="message assistant-message">
    <span className="message-avatar" />
    <div className="skeleton-reply"><span /><span /><span /><span /></div>
   </div>
  </div>
 </>;
}
