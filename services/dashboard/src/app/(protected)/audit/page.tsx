// Server-component shell that defers to a client child.
// Workaround for a Next.js 15 + custom-Babel manifest issue that fails the
// prerender of pure-client pages with `'use client'` directives.
import { AuditContent } from './_audit-content';

export default function AuditPage() {
  return <AuditContent />;
}
