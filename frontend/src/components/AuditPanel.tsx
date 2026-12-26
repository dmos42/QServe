import { useRef, useState } from 'react';
import { apiRequest, downloadRequest } from '../lib/api';
import type { SessionManager } from '../lib/session';
import { displayDate, errorMessage, hasPermission, saveBlob } from '../lib/ui';
import type { Language } from '../i18n';
import type { AuditEvent, AuditPage, Site } from '../types';

interface Props {
  session: SessionManager;
  online: boolean;
  language: Language;
  protocolId: string | null;
}

function text(language: Language, fr: string, en: string): string {
  return language === 'fr' ? fr : en;
}

export default function AuditPanel({ session, online, language, protocolId }: Props) {
  const user = session.requireUser();
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const [sites, setSites] = useState<Site[]>([]);
  const [siteId, setSiteId] = useState(user.roles.find((role) => role.site_id)?.site_id ?? '');
  const [domain, setDomain] = useState(user.roles.find((role) => role.domain)?.domain ?? '');
  const [criticalOnly, setCriticalOnly] = useState(false);
  const [after, setAfter] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [verification, setVerification] = useState('');
  const sequence = useRef(0);

  function pagePath(cursor: string | null): string {
    const params = new URLSearchParams({ limit: '100' });
    if (siteId) params.set('site_id', siteId);
    if (domain) params.set('domain', domain);
    if (criticalOnly) params.set('critical', 'true');
    if (cursor) params.set('after', cursor);
    return `/api/audit/page?${params.toString()}`;
  }

  async function perform(action: () => Promise<void>): Promise<void> {
    setBusy(true);
    setError('');
    try {
      await action();
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setBusy(false);
    }
  }

  async function load(reset: boolean): Promise<void> {
    if (!hasPermission(user, 'audit.read')) return;
    const current = ++sequence.current;
    await perform(async () => {
      await session.authorized(async (token) => {
        const cursor = reset ? null : after;
        const [siteItems, result] = await Promise.all([
          apiRequest<Site[]>(session.baseUrl, '/api/sites', token),
          apiRequest<AuditPage>(session.baseUrl, pagePath(cursor), token),
        ]);
        if (current !== sequence.current) return;
        setSites(siteItems);
        setEvents((existing) => {
          const source = reset ? [] : existing;
          const ids = new Set(source.map((item) => item.id));
          return [...source, ...result.events.filter((item) => !ids.has(item.id))];
        });
        setAfter(result.next_after);
        setHasMore(result.has_more);
      });
    });
  }

  async function verify(): Promise<void> {
    await perform(async () => {
      const result = await session.authorized((token) => apiRequest<{ valid: boolean; events: number }>(
        session.baseUrl,
        '/api/audit/verify',
        token,
      ));
      setVerification(text(
        language,
        `Chaîne d’audit valide : ${result.valid} (${result.events} événements)`,
        `Audit chain is valid: ${result.valid} (${result.events} events)`,
      ));
    });
  }

  async function exportCritical(): Promise<void> {
    if (!hasPermission(user, 'audit.read')) return;
    await perform(async () => {
      const params = new URLSearchParams({ critical: 'true' });
      if (siteId) params.set('site_id', siteId);
      if (domain) params.set('domain', domain);
      const blob = await session.authorized((token) => downloadRequest(
        session.baseUrl,
        `/api/audit/export?${params.toString()}`,
        token,
      ));
      saveBlob(blob, 'qserve-audit-critical.csv');
    });
  }

  async function exportProtocol(): Promise<void> {
    if (!protocolId || !hasPermission(user, 'audit.read')) return;
    await perform(async () => {
      const blob = await session.authorized((token) => downloadRequest(
        session.baseUrl,
        `/api/audit/export?entity_type=protocol&entity_id=${encodeURIComponent(protocolId)}`,
        token,
      ));
      saveBlob(blob, `qserve-audit-${protocolId}.csv`);
    });
  }

  return <section aria-label={text(language, 'Audit trail', 'Audit trail')}>
    <div className="section-heading"><div><h1>{text(language, 'Audit trail et preuves', 'Audit trail and evidence')}</h1><p className="muted">{text(language, 'Événements immuables, paginés et scopés par site/domaine', 'Immutable events, paginated and scoped by site/domain')}</p></div><div className="button-row"><button type="button" className="secondary" disabled={!online || busy || !hasPermission(user, 'audit.read')} onClick={() => void load(true)}>{text(language, 'Audit trail', 'Audit trail')}</button><button type="button" className="secondary" disabled={!online || busy || !hasPermission(user, 'audit.read')} onClick={() => void load(true)}>{text(language, 'Actualiser', 'Refresh')}</button>{hasPermission(user, 'quality.audit.verify') && <button type="button" className="secondary" disabled={!online || busy} onClick={() => void verify()}>{text(language, 'Vérifier la chaîne d’audit', 'Verify audit chain')}</button>}</div></div>
    {error && <p className="error banner" role="alert">{error}</p>}
    {verification && <p className="success banner" role="status">{verification}</p>}
    <div className="panel"><h2>{text(language, 'Filtres et exports', 'Filters and exports')}</h2><div className="form-grid"><label>{text(language, 'Site', 'Site')}<select aria-label={text(language, 'Site audit', 'Audit site')} value={siteId} onChange={(event) => setSiteId(event.target.value)}><option value="">—</option>{sites.map((site) => <option key={site.id} value={site.id}>{site.code} — {site.name}</option>)}</select></label><label>{text(language, 'Domaine', 'Domain')}<input value={domain} onChange={(event) => setDomain(event.target.value)} /></label><label className="check"><input type="checkbox" checked={criticalOnly} onChange={(event) => setCriticalOnly(event.target.checked)} />{text(language, 'Événements critiques uniquement', 'Critical events only')}</label><div className="button-row"><button type="button" disabled={!online || busy} onClick={() => void load(true)}>{text(language, 'Appliquer', 'Apply')}</button><button type="button" className="secondary" disabled={!online || busy} onClick={() => void exportCritical()}>{text(language, 'Exporter les événements critiques', 'Export critical events')}</button><button type="button" className="secondary" disabled={!online || busy || !protocolId} onClick={() => void exportProtocol()}>{text(language, 'Exporter l’audit du protocole', 'Export protocol audit')}</button></div></div></div>
    <div className="panel"><h2>{text(language, 'Événements', 'Events')} ({events.length})</h2>{events.length === 0 ? <p>—</p> : <div className="table-scroll"><table><thead><tr><th>Date</th><th>Action</th><th>Entity</th><th>Domain</th><th>User</th><th>Hash</th></tr></thead><tbody>{events.map((event) => <tr key={event.id}><td>{displayDate(event.occurred_at, language)}</td><td>{event.action}</td><td>{event.entity_type}/{event.entity_id}</td><td>{event.domain ?? '—'}</td><td>{event.user_id}</td><td><code>{event.hash.slice(0, 12)}…</code></td></tr>)}</tbody></table></div>}{hasMore && <button type="button" className="secondary" disabled={!online || busy} onClick={() => void load(false)}>{text(language, 'Charger 100 événements de plus', 'Load 100 more events')}</button>}</div>
  </section>;
}
