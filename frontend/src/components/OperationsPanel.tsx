import { useEffect, useState, type FormEvent } from 'react';
import { apiRequest, downloadRequest, formRequest } from '../lib/api';
import type { SessionManager } from '../lib/session';
import { displayDate, errorMessage, hasPermission, saveBlob } from '../lib/ui';
import type { Language } from '../i18n';
import type { Asset, BackupRecord, DashboardData, Deviation, ImportBatch, JsonValue, NotificationItem, RawDataSet, Site } from '../types';

interface Props {
  session: SessionManager;
  online: boolean;
  language: Language;
  protocolId: string | null;
}

function text(language: Language, fr: string, en: string): string {
  return language === 'fr' ? fr : en;
}

const RAW_PAGE_SIZE = 100;

export default function OperationsPanel({ session, online, language, protocolId }: Props) {
  const user = session.requireUser();
  const initialSite = user.roles.find((role) => role.site_id)?.site_id ?? '';
  const initialDomain = user.roles.find((role) => role.domain)?.domain ?? '';
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [sites, setSites] = useState<Site[]>([]);
  const [siteId, setSiteId] = useState(initialSite);
  const [domainFilter, setDomainFilter] = useState(initialDomain);
  const [startAt, setStartAt] = useState('');
  const [endAt, setEndAt] = useState('');
  const [responsibleId, setResponsibleId] = useState('');
  const [dashboard, setDashboard] = useState<DashboardData | null>(null);
  const [policyAssets, setPolicyAssets] = useState<Asset[]>([]);
  const [policyOffset, setPolicyOffset] = useState(0);
  const [policyHasMore, setPolicyHasMore] = useState(false);
  const [thresholdDrafts, setThresholdDrafts] = useState<Record<string, string>>({});
  const [deviations, setDeviations] = useState<Deviation[]>([]);
  const [deviationStatus, setDeviationStatus] = useState('');
  const [deviationOverdue, setDeviationOverdue] = useState(false);
  const [deviationOffset, setDeviationOffset] = useState(0);
  const [deviationHasMore, setDeviationHasMore] = useState(false);
  const [notifications, setNotifications] = useState<NotificationItem[]>([]);
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importKind, setImportKind] = useState('assets');
  const [importDryRun, setImportDryRun] = useState(true);
  const [updateExisting, setUpdateExisting] = useState(false);
  const [mapping, setMapping] = useState('{}');
  const [importResult, setImportResult] = useState<ImportBatch | null>(null);
  const [rawFile, setRawFile] = useState<File | null>(null);
  const [rawFormat, setRawFormat] = useState('csv');
  const [rawUnit, setRawUnit] = useState('C');
  const [rawResultId, setRawResultId] = useState('');
  const [rawItems, setRawItems] = useState<RawDataSet[]>([]);
  const [records, setRecords] = useState<JsonValue[]>([]);
  const [recordItem, setRecordItem] = useState<RawDataSet | null>(null);
  const [recordOffset, setRecordOffset] = useState(0);
  const [recordTotal, setRecordTotal] = useState(0);
  const [backups, setBackups] = useState<BackupRecord[]>([]);
  const [restoreFile, setRestoreFile] = useState<File | null>(null);
  const [restoreHash, setRestoreHash] = useState('');
  const [restoreReason, setRestoreReason] = useState('');
  const [restoreConfirmation, setRestoreConfirmation] = useState('');

  async function run(action: () => Promise<void>): Promise<void> {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      await action();
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setBusy(false);
    }
  }

  async function loadBackups(token: string): Promise<void> {
    if (hasPermission(user, 'backup.read')) {
      setBackups(await apiRequest<BackupRecord[]>(session.baseUrl, '/api/admin/backups', token));
    }
  }

  function deviationPath(offset: number): string {
    const params = new URLSearchParams({ offset: String(offset), limit: '100' });
    if (siteId) params.set('site_id', siteId);
    if (domainFilter) params.set('domain', domainFilter);
    if (startAt) params.set('start_at', new Date(startAt).toISOString());
    if (endAt) params.set('end_at', new Date(endAt).toISOString());
    if (responsibleId) params.set('created_by', responsibleId);
    if (deviationStatus) params.set('status', deviationStatus);
    if (deviationOverdue) params.set('overdue', 'true');
    return `/api/deviations?${params.toString()}`;
  }

  function policyPath(offset: number): string {
    const params = new URLSearchParams({ site_id: siteId, offset: String(offset), limit: '100' });
    if (domainFilter) params.set('domain', domainFilter);
    return `/api/assets?${params.toString()}`;
  }

  function thresholdsText(asset: Asset): string {
    return (asset.alert_thresholds ?? [90, 30, 7]).join(', ');
  }

  async function loadCommon(): Promise<void> {
    await session.authorized(async (token) => {
      const dashboardParams = new URLSearchParams({ limit: '100' });
      if (siteId) dashboardParams.set('site_id', siteId);
      if (domainFilter) dashboardParams.set('domain', domainFilter);
      if (startAt) dashboardParams.set('start_at', new Date(startAt).toISOString());
      if (endAt) dashboardParams.set('end_at', new Date(endAt).toISOString());
      if (responsibleId) dashboardParams.set('responsible_id', responsibleId);
      const query = `?${dashboardParams.toString()}`;
      const policyRequest = siteId && hasPermission(user, 'asset.read')
        ? apiRequest<Asset[]>(session.baseUrl, policyPath(0), token)
        : Promise.resolve([]);
      const dashboardRequest = hasPermission(user, 'search.read')
        ? apiRequest<DashboardData>(session.baseUrl, `/api/dashboard${query}`, token)
        : Promise.resolve(null);
      const notificationRequest = hasPermission(user, 'notification.read')
        ? apiRequest<NotificationItem[]>(session.baseUrl, '/api/notifications', token)
        : Promise.resolve([]);
      const deviationRequest = hasPermission(user, 'protocol.read')
        ? apiRequest<Deviation[]>(session.baseUrl, deviationPath(0), token)
        : Promise.resolve([]);
      const [siteList, dashboardData, notificationItems, deviationItems, policyItems] = await Promise.all([
        apiRequest<Site[]>(session.baseUrl, '/api/sites', token),
        dashboardRequest,
        notificationRequest,
        deviationRequest,
        policyRequest,
      ]);
      setSites(siteList);
      setDashboard(dashboardData);
      setNotifications(notificationItems);
      setDeviations(deviationItems);
      setDeviationOffset(deviationItems.length);
      setDeviationHasMore(deviationItems.length === 100);
      setPolicyAssets(policyItems);
      setPolicyOffset(policyItems.length);
      setPolicyHasMore(policyItems.length === 100);
      setThresholdDrafts(Object.fromEntries(policyItems.map((asset) => [asset.id, thresholdsText(asset)])));
      await loadBackups(token);
    });
  }

  async function loadMoreDeviations(): Promise<void> {
    await run(async () => {
      const items = await session.authorized((token) => apiRequest<Deviation[]>(session.baseUrl, deviationPath(deviationOffset), token));
      setDeviations((current) => {
        const ids = new Set(current.map((item) => item.id));
        return [...current, ...items.filter((item) => !ids.has(item.id))];
      });
      setDeviationOffset((current) => current + items.length);
      setDeviationHasMore(items.length === 100);
    });
  }

  async function loadMorePolicy(): Promise<void> {
    await run(async () => {
      const items = await session.authorized((token) => apiRequest<Asset[]>(session.baseUrl, policyPath(policyOffset), token));
      setPolicyAssets((current) => {
        const ids = new Set(current.map((item) => item.id));
        return [...current, ...items.filter((item) => !ids.has(item.id))];
      });
      setThresholdDrafts((current) => ({
        ...current,
        ...Object.fromEntries(items.map((asset) => [asset.id, thresholdsText(asset)])),
      }));
      setPolicyOffset((current) => current + items.length);
      setPolicyHasMore(items.length === 100);
    });
  }

  async function saveThresholds(asset: Asset): Promise<void> {
    const raw = thresholdDrafts[asset.id] ?? thresholdsText(asset);
    const thresholds = raw.split(',').map((item) => Number(item.trim()));
    if (
      raw.trim() === '' || thresholds.length > 8 ||
      thresholds.some((day) => !Number.isInteger(day) || day < 1 || day > 3650) ||
      new Set(thresholds).size !== thresholds.length
    ) {
      setError(text(language, 'Saisir 1 à 8 seuils uniques, entiers, entre 1 et 3650 jours.', 'Enter 1 to 8 unique integer thresholds between 1 and 3650 days.'));
      return;
    }
    await run(async () => {
      await session.authorized((token) => apiRequest<Asset>(
        session.baseUrl,
        `/api/assets/${asset.id}`,
        token,
        'PUT',
        {
          version: asset.version,
          alert_thresholds: thresholds,
          change_reason: text(language, 'Mise à jour contrôlée des seuils d’alerte', 'Controlled alert threshold update'),
        },
      ));
      await loadCommon();
      setMessage(text(language, `Seuils enregistrés pour ${asset.code}.`, `Thresholds saved for ${asset.code}.`));
    });
  }

  async function loadRaw(): Promise<void> {
    if (!protocolId) {
      setRawItems([]);
      setRecordItem(null);
      setRecords([]);
      return;
    }
    const items = await session.authorized((token) => apiRequest<RawDataSet[]>(
      session.baseUrl,
      `/api/raw-data?protocol_id=${encodeURIComponent(protocolId)}`,
      token,
    ));
    setRawItems(items);
    setRecordItem(null);
    setRecords([]);
  }

  useEffect(() => {
    if (online) void run(loadCommon);
  }, [online]);

  useEffect(() => {
    if (online) void run(loadRaw);
    else {
      setRawItems([]);
      setRecordItem(null);
      setRecords([]);
    }
  }, [online, protocolId]);

  async function download(path: string, filename: string): Promise<void> {
    await run(async () => {
      const blob = await session.authorized((token) => downloadRequest(session.baseUrl, path, token));
      saveBlob(blob, filename);
    });
  }

  async function evaluateAlerts(): Promise<void> {
    await run(async () => {
      const params = new URLSearchParams();
      if (siteId) params.set('site_id', siteId);
      if (domainFilter) params.set('domain', domainFilter);
      const path = `/api/requalification/evaluate?${params.toString()}`;
      const result = await session.authorized((token) => apiRequest<{
        notifications_created: number;
        stages: Record<string, number>;
      }>(session.baseUrl, path, token, 'POST', {}));
      await loadCommon();
      setMessage(text(
        language,
        `Échéances évaluées : ${result.notifications_created} notification(s), ${JSON.stringify(result.stages)}.`,
        `Due dates evaluated: ${result.notifications_created} notification(s), ${JSON.stringify(result.stages)}.`,
      ));
    });
  }

  async function markRead(notificationId: string): Promise<void> {
    await run(async () => {
      await session.authorized((token) => apiRequest(session.baseUrl, `/api/notifications/${notificationId}/read`, token, 'POST', {}));
      setNotifications((current) => current.map((item) => item.id === notificationId ? { ...item, read_at: new Date().toISOString() } : item));
    });
  }

  async function submitImport(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (!importFile) return;
    await run(async () => {
      const form = new FormData();
      form.append('file', importFile);
      form.append('kind', importKind);
      form.append('dry_run', String(importDryRun));
      form.append('update_existing', String(updateExisting));
      form.append('mapping', mapping);
      if (protocolId) form.append('protocol_id', protocolId);
      const result = await session.authorized((token) => formRequest<ImportBatch>(session.baseUrl, '/api/imports', token, form));
      setImportResult(result);
      setMessage(text(language, `Import ${result.status}`, `Import ${result.status}`));
    });
  }

  async function submitRawData(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (!rawFile || !protocolId) return;
    await run(async () => {
      const form = new FormData();
      form.append('protocol_id', protocolId);
      form.append('file', rawFile);
      form.append('format', rawFormat);
      form.append('unit', rawUnit);
      if (rawResultId) form.append('result_id', rawResultId);
      const item = await session.authorized((token) => formRequest<RawDataSet>(session.baseUrl, '/api/raw-data', token, form));
      setRawItems((current) => [item, ...current]);
      setRawFile(null);
      setMessage(text(language, `${item.record_count} enregistrements importés`, `${item.record_count} records imported`));
    });
  }

  async function showRecords(item: RawDataSet, offset: number): Promise<void> {
    await run(async () => {
      const result = await session.authorized((token) => apiRequest<{
        records: JsonValue[];
        total: number;
      }>(
        session.baseUrl,
        `/api/raw-data/${item.id}/records?offset=${offset}&limit=${RAW_PAGE_SIZE}`,
        token,
      ));
      setRecordItem(item);
      setRecordOffset(offset);
      setRecordTotal(result.total);
      setRecords(result.records);
    });
  }

  async function createBackup(kind: 'backups' | 'archive'): Promise<void> {
    await run(async () => {
      await session.authorized((token) => apiRequest(session.baseUrl, `/api/admin/${kind}`, token, 'POST', {}));
      await session.authorized(loadBackups);
      setMessage(text(language, 'Archive créée et vérifiée', 'Archive created and verified'));
    });
  }

  async function restoreBackup(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (!restoreFile) return;
    await run(async () => {
      const form = new FormData();
      form.append('file', restoreFile);
      form.append('expected_sha256', restoreHash);
      form.append('reason', restoreReason);
      form.append('confirmation', restoreConfirmation);
      await session.authorized((token) => formRequest(session.baseUrl, '/api/admin/restore', token, form));
      setRestoreFile(null);
      setRestoreHash('');
      setRestoreReason('');
      setRestoreConfirmation('');
      setMessage(text(language, 'Restauration terminée', 'Restore completed'));
    });
  }

  const exportSite = `${siteId ? `site_id=${encodeURIComponent(siteId)}&` : ''}${domainFilter ? `domain=${encodeURIComponent(domainFilter)}&` : ''}`;
  const canRestore = hasPermission(user, 'backup.restore');
  const recordStart = records.length > 0 ? recordOffset + 1 : 0;
  const recordEnd = recordOffset + records.length;

  return <section>
    <div className="section-heading"><div><h1>{text(language, 'Opérations réglementées', 'Regulated operations')}</h1><p className="muted">{text(language, 'Fonctions en ligne, avec autorisation vérifiée par le serveur', 'Online functions, with server-side authorization')}</p></div><button className="secondary" disabled={!online || busy} onClick={() => void run(loadCommon)}>{text(language, 'Actualiser', 'Refresh')}</button></div>
    {error && <p className="error banner" role="alert">{error}</p>}
    {message && <p className="success banner" role="status">{message}</p>}
    {!online && <p className="empty">{text(language, 'Ces fonctions nécessitent une connexion au serveur interne.', 'These functions require a connection to the internal server.')}</p>}

    <div className="panel"><h2>{text(language, 'Tableau de bord H-MAX', 'H-MAX dashboard')}</h2><div className="form-grid"><label>{text(language, 'Site', 'Site')}<select value={siteId} onChange={(event) => setSiteId(event.target.value)}><option value="">—</option>{sites.map((site) => <option key={site.id} value={site.id}>{site.code} — {site.name}</option>)}</select></label><label>{text(language, 'Domaine', 'Domain')}<input value={domainFilter} onChange={(event) => setDomainFilter(event.target.value)} /></label><label>{text(language, 'Début (fuseau local)', 'Start (local timezone)')}<input type="datetime-local" value={startAt} onChange={(event) => setStartAt(event.target.value)} /></label><label>{text(language, 'Fin (fuseau local)', 'End (local timezone)')}<input type="datetime-local" value={endAt} onChange={(event) => setEndAt(event.target.value)} /></label><label>{text(language, 'Responsable (user ID)', 'Responsible (user ID)')}<input value={responsibleId} onChange={(event) => setResponsibleId(event.target.value)} /></label><div className="button-row"><button disabled={!online || busy || !hasPermission(user, 'search.read')} onClick={() => void run(loadCommon)}>{text(language, 'Appliquer', 'Apply')}</button>{hasPermission(user, 'notification.create') && <button className="secondary" disabled={!online || busy} onClick={() => void evaluateAlerts()}>{text(language, 'Évaluer les échéances', 'Evaluate due dates')}</button>}</div></div>
      {dashboard && <><div className="table-scroll"><table><tbody>{Object.entries(dashboard.counts).filter(([key]) => key !== 'by_status').map(([key, value]) => <tr key={key}><th>{key}</th><td>{String(value)}</td></tr>)}</tbody></table></div><p className="muted">{text(language, 'Statuts', 'Statuses')}: {JSON.stringify(dashboard.counts.by_status)}</p>{dashboard.task_stages.length > 0 && <div className="table-scroll"><table><thead><tr><th>{text(language, 'Stade', 'Stage')}</th><th>{text(language, 'En attente', 'Pending')}</th><th>{text(language, 'En retard', 'Overdue')}</th><th>{text(language, 'Terminées', 'Completed')}</th><th>{text(language, 'Durée moyenne (s)', 'Average duration (s)')}</th></tr></thead><tbody>{dashboard.task_stages.map((stage) => <tr key={stage.stage}><th>{stage.stage}</th><td>{stage.pending}</td><td>{stage.overdue}</td><td>{stage.completed}</td><td>{stage.average_completion_seconds === null ? '—' : Math.round(stage.average_completion_seconds)}</td></tr>)}</tbody></table></div>}<p className="muted">{text(language, 'Écarts par statut', 'Deviations by status')}: {JSON.stringify(dashboard.deviation_metrics.by_status)} · {text(language, 'Clôture moyenne (s)', 'Average closure (s)')}: {dashboard.deviation_metrics.average_closure_seconds === null ? '—' : Math.round(dashboard.deviation_metrics.average_closure_seconds)}</p><AlertAssets title={text(language, 'Requalification', 'Requalification')} assets={dashboard.requalification} language={language} /><AlertAssets title={text(language, 'Étalonnage', 'Calibration')} assets={dashboard.calibration} language={language} /></>}
    </div>

    <div className="panel"><h2>{text(language, 'Politique d’alerte des actifs', 'Asset alert policy')}</h2><p className="muted">{text(language, 'Seuils en jours, du plus lointain au plus proche. Le stade en retard est toujours évalué. Chaque changement est versionné et audité.', 'Thresholds in days, from furthest to nearest. Overdue is always evaluated. Every change is versioned and audited.')}</p>
      {!siteId ? <p className="empty">{text(language, 'Sélectionnez un site pour configurer les actifs.', 'Select a site to configure assets.')}</p> : policyAssets.length === 0 ? <p>—</p> : policyAssets.map((asset) => <article className="conflict" key={asset.id}><div className="card-title"><strong>{asset.code} — {asset.name}</strong><span className="badge">v{asset.version}</span></div><p className="muted">{asset.domain} · {text(language, 'Requalification', 'Requalification')}: {displayDate(asset.qualification_due_at, language)} · {text(language, 'Étalonnage', 'Calibration')}: {displayDate(asset.calibration_valid_until, language)}</p><div className="form-grid"><label>{text(language, 'Seuils d’alerte (jours)', 'Alert thresholds (days)')}<input aria-label={`${text(language, 'Seuils d’alerte pour', 'Alert thresholds for')} ${asset.code}`} value={thresholdDrafts[asset.id] ?? thresholdsText(asset)} onChange={(event) => setThresholdDrafts((current) => ({ ...current, [asset.id]: event.target.value }))} /></label><div className="button-row"><button className="secondary" disabled={!online || busy || !hasPermission(user, 'asset.update')} onClick={() => void saveThresholds(asset)}>{text(language, 'Enregistrer les seuils', 'Save thresholds')}</button></div></div></article>)}
      {policyHasMore && <button className="secondary" disabled={!online || busy} onClick={() => void loadMorePolicy()}>{text(language, 'Charger 100 actifs de plus', 'Load 100 more assets')}</button>}
    </div>

    <div className="panel"><h2>{text(language, 'Suivi des écarts', 'Deviation tracking')}</h2><div className="form-grid"><label>{text(language, 'Statut', 'Status')}<select value={deviationStatus} onChange={(event) => setDeviationStatus(event.target.value)}><option value="">—</option><option value="open">open</option><option value="approved">approved</option><option value="rejected">rejected</option></select></label><label className="check"><input type="checkbox" checked={deviationOverdue} onChange={(event) => setDeviationOverdue(event.target.checked)} />{text(language, 'En retard uniquement', 'Overdue only')}</label><div className="button-row"><button disabled={!online || busy || !hasPermission(user, 'protocol.read')} onClick={() => void run(loadCommon)}>{text(language, 'Appliquer', 'Apply')}</button></div></div>
      {deviations.length === 0 ? <p>—</p> : deviations.map((item) => <article className="conflict" key={item.id}><div className="card-title"><strong>{item.protocol_id}{item.step_key ? ` · ${item.step_key}` : ''}</strong><span className={`badge ${item.is_overdue ? 'danger' : item.status === 'approved' ? 'ok' : 'warning'}`}>{item.is_overdue ? text(language, 'En retard', 'Overdue') : item.status}</span></div><p>{item.description}</p><p className="muted">{text(language, 'Créé le', 'Created')} {displayDate(item.created_at, language)} · {text(language, 'Échéance', 'Due')} {displayDate(item.due_at, language)} · {text(language, 'Responsable', 'Owner')} {item.created_by}</p></article>)}
      {deviationHasMore && <button className="secondary" disabled={!online || busy} onClick={() => void loadMoreDeviations()}>{text(language, 'Charger 100 de plus', 'Load 100 more')}</button>}
    </div>

    <div className="panel"><h2>{text(language, 'Exports contrôlés', 'Controlled exports')}</h2><div className="button-row"><button className="secondary" disabled={!online || busy || !siteId || !hasPermission(user, 'asset.read')} onClick={() => void download(`/api/exports/assets?${exportSite}format=csv`, 'qserve-assets.csv')}>{text(language, 'Actifs CSV', 'Assets CSV')}</button><button className="secondary" disabled={!online || busy || !hasPermission(user, 'protocol.read')} onClick={() => void download(`/api/exports/protocols?${exportSite}format=xlsx`, 'qserve-protocols.xlsx')}>{text(language, 'Protocoles XLSX', 'Protocols XLSX')}</button><button className="secondary" disabled={!online || busy || !hasPermission(user, 'search.read')} onClick={() => void download(`/api/exports/requalification?${exportSite}format=csv`, 'qserve-due.csv')}>{text(language, 'Échéances CSV', 'Due dates CSV')}</button></div></div>

    <div className="panel"><h2>{text(language, 'Notifications', 'Notifications')}</h2>{notifications.length === 0 ? <p>—</p> : notifications.map((item) => <article className="conflict" key={item.id}><strong>{item.title}</strong><p>{item.body}</p><p className="muted">{displayDate(item.created_at, language)} · {item.status}{item.read_at ? ` · ${displayDate(item.read_at, language)}` : ''}</p>{!item.read_at && <button className="secondary" disabled={!online || busy} onClick={() => void markRead(item.id)}>{text(language, 'Marquer comme lue', 'Mark as read')}</button>}</article>)}</div>

    {hasPermission(user, 'import.create') && <form className="panel" onSubmit={(event) => void submitImport(event)}><h2>{text(language, 'Import et migration', 'Import and migration')}</h2><div className="form-grid"><label>{text(language, 'Fichier', 'File')}<input type="file" required accept=".csv,.xlsx,.xlsm,.docx,.pdf,.txt,.json,.xml" onChange={(event) => setImportFile(event.target.files?.[0] ?? null)} /></label><label>Type<select value={importKind} onChange={(event) => setImportKind(event.target.value)}><option value="assets">Assets</option><option value="documents">Documents</option></select></label><label>Mapping JSON<textarea value={mapping} onChange={(event) => setMapping(event.target.value)} /></label><label className="check"><input type="checkbox" checked={importDryRun} onChange={(event) => setImportDryRun(event.target.checked)} />{text(language, 'Simulation sans écriture', 'Dry run without writes')}</label><label className="check"><input type="checkbox" checked={updateExisting} onChange={(event) => setUpdateExisting(event.target.checked)} />{text(language, 'Mise à jour versionnée autorisée', 'Allow versioned updates')}</label></div><button disabled={!online || busy || !importFile || (importKind === 'documents' && !protocolId)} type="submit">{text(language, 'Analyser / importer', 'Analyze / import')}</button>{importResult && <><pre className="data-preview">{JSON.stringify(importResult, null, 2)}</pre>{hasPermission(user, 'import.read') && <button type="button" className="secondary" disabled={!online || busy} onClick={() => void download(`/api/imports/${importResult.id}/reconciliation/export`, `qserve-reconciliation-${importResult.id}.csv`)}>{text(language, 'Télécharger la preuve de réconciliation CSV', 'Download CSV reconciliation proof')}</button>}</>}</form>}

    <form className="panel" onSubmit={(event) => void submitRawData(event)}><h2>{text(language, 'Données brutes du protocole', 'Protocol raw data')}</h2>{!protocolId ? <p className="muted">{text(language, 'Ouvrez un protocole pour importer ses données brutes.', 'Open a protocol to import its raw data.')}</p> : <>{hasPermission(user, 'attachment.create') && <><div className="form-grid"><label>{text(language, 'Fichier CSV, JSON ou XML', 'CSV, JSON or XML file')}<input type="file" required accept=".csv,.json,.xml" onChange={(event) => setRawFile(event.target.files?.[0] ?? null)} /></label><label>Format<select value={rawFormat} onChange={(event) => setRawFormat(event.target.value)}><option value="csv">CSV</option><option value="json">JSON</option><option value="xml">XML</option></select></label><label>{text(language, 'Unité normalisée', 'Normalized unit')}<input required value={rawUnit} onChange={(event) => setRawUnit(event.target.value)} /></label><label>Result ID (optionnel)<input value={rawResultId} onChange={(event) => setRawResultId(event.target.value)} /></label></div><button disabled={!online || busy || !rawFile} type="submit">{text(language, 'Importer et normaliser', 'Import and normalize')}</button></>}</>}
      {rawItems.map((item) => <article className="conflict" key={item.id}><strong>{item.format} · {item.record_count} · {item.unit}</strong><code>{item.records_sha256}</code><p className="muted">{displayDate(item.created_at, language)}</p><div className="button-row"><button type="button" className="secondary" disabled={!online || busy} onClick={() => void showRecords(item, 0)}>{text(language, 'Voir les enregistrements', 'View records')}</button><button type="button" className="secondary" disabled={!online || busy} onClick={() => void download(`/api/raw-data/${item.id}/source`, `qserve-raw-${item.id}`)}>{text(language, 'Source originale', 'Original source')}</button></div></article>)}
      {recordItem && <div className="data-viewer"><p role="status">{recordStart}–{recordEnd} {text(language, 'sur', 'of')} {recordTotal}</p>{records.length > 0 && <pre className="data-preview" tabIndex={0} aria-label={text(language, 'Enregistrements bruts', 'Raw records')}>{JSON.stringify(records, null, 2)}</pre>}<div className="button-row"><button type="button" className="secondary" disabled={!online || busy || recordOffset === 0} onClick={() => void showRecords(recordItem, Math.max(0, recordOffset - RAW_PAGE_SIZE))}>{text(language, 'Précédent', 'Previous')}</button><button type="button" className="secondary" disabled={!online || busy || recordEnd >= recordTotal} onClick={() => void showRecords(recordItem, recordOffset + RAW_PAGE_SIZE)}>{text(language, 'Suivant', 'Next')}</button></div></div>}
    </form>

    {hasPermission(user, 'backup.read') && <div className="panel"><h2>{text(language, 'Continuité et archives', 'Continuity and archives')}</h2><div className="button-row">{hasPermission(user, 'backup.admin') && <button disabled={!online || busy} onClick={() => void createBackup('backups')}>{text(language, 'Créer un backup chiffré et signé', 'Create encrypted and signed backup')}</button>}{hasPermission(user, 'archive.admin') && <button className="secondary" disabled={!online || busy} onClick={() => void createBackup('archive')}>{text(language, 'Créer une archive de fin de vie', 'Create end-of-life archive')}</button>}</div>{backups.map((item) => <article className="conflict" key={item.id}><strong>{item.kind} · {item.status}</strong><span>{item.filename} · {item.size_bytes} bytes</span><code>{item.sha256}</code><span className="muted">{displayDate(item.created_at, language)}</span>{item.status === 'completed' && (item.kind === 'backup' || item.kind === 'archive') && <button className="secondary" disabled={!online || busy} onClick={() => void download(`/api/admin/backups/${item.id}/content`, item.filename)}>{text(language, 'Télécharger', 'Download')}</button>}</article>)}</div>}

    {canRestore && <form className="panel" onSubmit={(event) => void restoreBackup(event)}><h2>{text(language, 'Restauration en maintenance', 'Maintenance-mode restore')}</h2><p className="muted">{text(language, 'La confirmation RESTORE, le SHA-256 et un motif sont obligatoires. Un rollback est tenté en cas d’échec.', 'RESTORE confirmation, SHA-256 and a reason are required. Rollback is attempted on failure.')}</p><div className="form-grid"><label>{text(language, 'Backup .qserve ou ZIP legacy autorisé', 'Encrypted .qserve backup or explicitly allowed legacy ZIP')}<input type="file" required accept=".qserve,.zip" onChange={(event) => setRestoreFile(event.target.files?.[0] ?? null)} /></label><label>SHA-256<input required pattern="[0-9a-f]{64}" value={restoreHash} onChange={(event) => setRestoreHash(event.target.value)} /></label><label className="wide">{text(language, 'Motif', 'Reason')}<textarea required minLength={10} value={restoreReason} onChange={(event) => setRestoreReason(event.target.value)} /></label><label>{text(language, 'Confirmation', 'Confirmation')}<input required value={restoreConfirmation} onChange={(event) => setRestoreConfirmation(event.target.value)} placeholder="RESTORE" /></label></div><button type="submit" disabled={!online || busy || !restoreFile}>{text(language, 'Restaurer', 'Restore')}</button></form>}
  </section>;
}

function AlertAssets({ title, assets, language }: { title: string; assets: Asset[]; language: Language }) {
  return <div><h3>{title} ({assets.length})</h3>{assets.slice(0, 10).map((asset) => <p key={asset.id}>{asset.code} — {asset.name} · {displayDate(asset.qualification_due_at ?? asset.calibration_valid_until, language)} · {text(language, 'Seuils', 'Thresholds')} {(asset.alert_thresholds ?? [90, 30, 7]).join('/')}</p>)}</div>;
}
