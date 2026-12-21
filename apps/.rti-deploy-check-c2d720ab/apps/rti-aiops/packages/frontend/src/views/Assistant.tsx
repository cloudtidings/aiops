import { MessageSquare, Send } from 'lucide-react';
import { Button, Card, ViewHeader } from '../components/ui';

export function Assistant() {
  return (
    <>
      <ViewHeader eyebrow="Operator assistant" title="AI chat">
        A read-only conversation with the Fabric Operations Agent.
      </ViewHeader>
      <Card title="Chat unavailable" icon={MessageSquare} subtitle="Integration not configured">
        <p role="status">
          Chat is not connected yet. A Microsoft Foundry model and a verified connection to the
          Operations Agent using each operator&apos;s permissions are required.
        </p>
        <p className="muted small">
          No messages or telemetry are sent to an AI service from this page. Mirrored-catalog access has not been verified.
        </p>
        <label className="field" htmlFor="assistant-message">
          <span>Message</span>
          <textarea id="assistant-message" rows={3} disabled placeholder="Chat will be available after setup" />
        </label>
        <div>
          <Button variant="primary" icon={<Send size={14} aria-hidden />} disabled>Send</Button>
        </div>
      </Card>
    </>
  );
}
