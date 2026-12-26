import { useEffect, useMemo, useState } from 'react';
import { apiRequest } from '../lib/api';
import type { SessionManager } from '../lib/session';
import { displayDate, errorMessage } from '../lib/ui';
import type { Language } from '../i18n';
import type { InspectionSnapshot } from '../types';

interface Props {
  session: SessionManager;
  online: boolean;
  language: Language;
  protocolId: string;
}

type EntityType = 'protocol' | 'asset' | 'template' | 'workflow' | 'result' | 'deviation' | 'task' | 'report' | 'attachment';

interface EntityRow {
  type: EntityType;
  id: string;
  label: string;
  parent: string;
  status: string;
}

const AUDIT_TYPES: Record<EntityType, string> = {
  protocol: 'protocol',
  asset: 'asset',
  template: 'template',
  workflow: 'workflow',
  result: 'protocol_result',
  deviation: 'deviation',
  task: 'workflow_task',
  report: 'report',
  attachment: 'attachment',
};

function text(language: Language, fr: string, en: string): string {
  return language === 'fr' ? fr : en;
}

function typeLabel(language: Language, type: EntityType): string {
  const labels: Record<EntityType, [string, string]> = {
    protocol: ['Protocole', 'Protocol'],
    asset: ['Équipement', 'Asset'],
    template: ['Modèle', 'Template'],
    workflow: ['Workflow', 'Workflow'],
    result: ['Résultat', 'Result'],
    deviation: ['Écart', 'Deviation'],
    task: ['Tâche', 'Task'],
    report: ['Rapport', 'Report'],
    attachment: ['Pièce jointe', 'Attachment'],
  };
  return labels[type][language === 'fr' ? 0 : 1];
}

export default function TraceabilityPanel({ session, online, language, protocolId }: Props) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [snapshot, setSnapshot] = useState<InspectionSnapshot | null>(null);
  const [selected, setSelected] = useState<EntityRow | null>(null);

  useEffect(() => {
    setSnapshot(null);
    setSelected(null);
    setError('');
  }, [protocolId]);

  async function load(): Promise<void> {
    setBusy(true);
    setError('');
    setSnapshot(null);
    setSelected(null);
    try {
      const result = await session.authorized((token) => apiRequest<InspectionSnapshot>(
        session.baseUrl,
        `/api/inspection/protocols/${encodeURIComponent(protocolId)}`,
        token,
      ));
      setSnapshot(result);
      setSelected({
        type: 'protocol',
        id: result.protocol.id,
        label: result.protocol.code,
        parent: '—',
        status: result.protocol.status,
      });
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setBusy(false);
    }
  }

  const entities = useMemo<EntityRow[]>(() => {
    if (!snapshot) return [];
    const protocol = snapshot.protocol;
    return [
      { type: 'protocol', id: protocol.id, label: protocol.code, parent: '—', status: protocol.status },
      { type: 'asset', id: snapshot.asset.id, label: `${snapshot.asset.code} — ${snapshot.asset.name}`, parent: protocol.code, status: snapshot.asset.qualification_status },
      { type: 'template', id: snapshot.template.id, label: `${snapshot.template.code} v${snapshot.template.version}`, parent: protocol.code, status: snapshot.template.status },
      ...(snapshot.workflow ? [{ type: 'workflow' as const, id: snapshot.workflow.id, label: `${snapshot.workflow.code} v${snapshot.workflow.version}`, parent: protocol.code, status: snapshot.workflow.status }] : []),
      ...snapshot.results.map((item): EntityRow => ({ type: 'result', id: item.id, label: `${item.step_key} v${item.version}`, parent: protocol.code, status: item.acceptance_status })),
      ...snapshot.deviations.map((item): EntityRow => ({ type: 'deviation', id: item.id, label: `${item.step_key ?? typeLabel(language, 'deviation')} v${item.version}`, parent: protocol.code, status: item.status })),
      ...snapshot.tasks.map((item): EntityRow => ({ type: 'task', id: item.id, label: item.step_key, parent: protocol.code, status: item.status })),
      ...snapshot.reports.map((item): EntityRow => ({ type: 'report', id: item.id, label: `Report v${item.version}`, parent: protocol.code, status: item.status })),
      ...snapshot.attachments.map((item): EntityRow => ({ type: 'attachment', id: item.id, label: item.original_name, parent: protocol.code, status: text(language, 'joint', 'attached') })),
    ];
  }, [snapshot, language]);

  const signatures = snapshot && selected ? snapshot.signatures.filter((item) => item.entity_id === selected.id && item.entity_type === selected.type) : [];
  const events = snapshot && selected ? snapshot.audit_trail.filter((item) => item.entity_id === selected.id && item.entity_type === AUDIT_TYPES[selected.type]) : [];

  return <section className="panel traceability-panel"><div className="section-heading"><div><h2>{text(language, 'Matrice de traçabilité', 'Traceability matrix')}</h2><p className="muted">{text(language, 'Relations en lecture seule entre les enregistrements et leurs preuves.', 'Read-only relationships between records and their evidence.')}</p></div><button className="secondary" disabled={!online || busy} onClick={() => void load()}>{snapshot ? text(language, 'Actualiser la matrice', 'Refresh matrix') : text(language, 'Charger la matrice de traçabilité', 'Load traceability matrix')}</button></div>
    {error && <p className="error" role="alert">{error}</p>}
    {busy && <p className="muted" role="status">{text(language, 'Chargement…', 'Loading…')}</p>}
    {snapshot && <><p className="muted">{entities.length} {text(language, 'enregistrements liés', 'linked records')} · {snapshot.signatures.length} signatures · {snapshot.audit_trail.length} {text(language, 'événements', 'events')}</p><div className="table-scroll"><table id="traceability-entities"><caption className="muted">{text(language, 'Relations du protocole', 'Protocol relationships')}</caption><thead><tr><th>{text(language, 'Parent', 'Parent')}</th><th>{text(language, 'Enregistrement', 'Record')}</th><th>Type</th><th>{text(language, 'Statut', 'Status')}</th></tr></thead><tbody>{entities.map((entity) => <tr key={`${entity.type}:${entity.id}`}><td>{entity.parent}</td><td><button className="link" onClick={() => setSelected(entity)}>{entity.label}</button></td><td>{typeLabel(language, entity.type)}</td><td><span className="badge">{entity.status}</span></td></tr>)}</tbody></table></div>
      {selected && <section className="trace-detail" aria-live="polite"><h3>{typeLabel(language, selected.type)} {text(language, 'détails', 'details')}</h3><p><code>{selected.id}</code></p><h4>Signatures ({signatures.length})</h4>{signatures.length === 0 ? <p>—</p> : <div className="table-scroll"><table><thead><tr><th>{text(language, 'Sens', 'Meaning')}</th><th>{text(language, 'Signataire', 'Signer')}</th><th>Date</th></tr></thead><tbody>{signatures.map((item) => <tr key={item.id}><td>{item.meaning}</td><td>{item.signer_id}</td><td>{displayDate(item.signed_at, language)}</td></tr>)}</tbody></table></div>}<h4>{text(language, 'Piste d’audit', 'Audit trail')} ({events.length})</h4>{events.length === 0 ? <p>—</p> : <div className="table-scroll"><table><thead><tr><th>Action</th><th>Date</th><th>Hash</th></tr></thead><tbody>{events.map((item) => <tr key={item.event_id}><td>{item.action}</td><td>{displayDate(item.occurred_at, language)}</td><td><code>{item.hash.slice(0, 12)}…</code></td></tr>)}</tbody></table></div>}</section>}
    </>}
  </section>;
}
