import { lazy, Suspense, useEffect, useMemo, useRef, useState, type FocusEvent as ReactFocusEvent } from 'react';
import type { Asset, AuditEvent, ConclusionProposal, JsonValue, LocalResult, Protocol, ProtocolStep, Report, SignedPackage, Site, SyncEvent, SyncReceipt, Template, WorkflowDefinition } from './types';
import { OfflineError, apiRequest, downloadRequest, protocolsRequest } from './lib/api';
import { evaluateAcceptance } from './lib/acceptance';
import { QServeDatabase, type OutboxRecord } from './lib/db';
import { SessionManager } from './lib/session';
import { cancelConflict, changeProtocolStatus, createDeviation, downloadProtocol, resolveConflict, saveAttachment, saveResult, storedProtocols, synchronize } from './lib/protocol';
import { displayDate, errorMessage, hasPermission, saveBlob } from './lib/ui';
import { PAGE_SIZE, appendUnique, pagedPath } from './lib/pagination';
import { translate, type CopyKey, type Language } from './i18n';

const OperationsPanel = lazy(() => import('./components/OperationsPanel'));
const WorkflowPanel = lazy(() => import('./components/WorkflowPanel'));
const MfaPanel = lazy(() => import('./components/MfaPanel'));
const Scanner = lazy(() => import('./components/Scanner'));
const TraceabilityPanel = lazy(() => import('./components/TraceabilityPanel'));

type Tab = 'protocols' | 'execution' | 'operations' | 'workflows' | 'sync' | 'admin';
type LoginMode = 'online' | 'offline';
type Outstanding = OutboxRecord & { event: SyncEvent };

interface SearchResult {
  type: 'asset' | 'protocol' | 'result' | 'deviation' | 'template' | 'report' | 'attachment' | 'raw_data';
  id: string;
  code: string;
  label: string;
  record: {
    protocol_id?: string;
  };
}

interface SearchResponse {
  results: SearchResult[];
  has_more?: boolean;
  next_after?: string | null;
}

const SEARCH_TYPE_LABELS: Record<SearchResult['type'], [string, string]> = {
  asset: ['Équipement', 'Asset'],
  protocol: ['Protocole', 'Protocol'],
  result: ['Résultat', 'Result'],
  deviation: ['Écart', 'Deviation'],
  template: ['Modèle', 'Template'],
  report: ['Rapport', 'Report'],
  attachment: ['Pièce jointe', 'Attachment'],
  raw_data: ['Donnée brute', 'Raw data'],
};

const DEFAULT_TRANSITIONS: Record<string, string[]> = {
  draft: ['in_review', 'rejected'],
  in_review: ['approved', 'rejected', 'draft'],
  approved: ['in_progress', 'rejected'],
  in_progress: ['suspended', 'results_review'],
  suspended: ['in_progress', 'rejected'],
  results_review: ['report_draft', 'in_progress', 'rejected'],
  report_draft: ['report_review', 'results_review'],
  report_review: ['closed', 'report_draft', 'rejected'],
  rejected: ['draft'],
  closed: [],
};

const STATUS_PERMISSIONS: Record<string, string> = {
  in_review: 'protocol.review.submit',
  approved: 'quality.protocol.approve',
  in_progress: 'protocol.execute',
  suspended: 'protocol.execute',
  results_review: 'protocol.results.submit',
  report_draft: 'protocol.results.review',
  report_review: 'report.submit',
  closed: 'quality.report.approve',
  rejected: 'protocol.reject',
  draft: 'protocol.review.return',
};

function keepMobileFocusVisible(event: ReactFocusEvent<HTMLElement>): void {
  if (window.matchMedia('(max-width: 700px)').matches) {
    event.target.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'auto' });
  }
}

function deviceIdentifier(): string {
  const key = 'qserve.device.id';
  const existing = localStorage.getItem(key);
  if (existing) return existing;
  const value = `device-${crypto.randomUUID()}`;
  localStorage.setItem(key, value);
  return value;
}

export default function App() {
  const [runtime] = useState(() => {
    const db = new QServeDatabase();
    return { db, session: new SessionManager(db, '', deviceIdentifier()) };
  });
  const { db, session } = runtime;
  const [language, setLanguage] = useState<Language>(() => localStorage.getItem('qserve.language') === 'en' ? 'en' : 'fr');
  const [ready, setReady] = useState(false);
  const [authenticated, setAuthenticated] = useState(false);
  const [online, setOnline] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [mfaCode, setMfaCode] = useState('');
  const [baseUrl, setBaseUrl] = useState(() => localStorage.getItem('qserve.server') ?? '');
  const [tab, setTab] = useState<Tab>('protocols');
  const [protocols, setProtocols] = useState<Protocol[]>([]);
  const [protocolOffset, setProtocolOffset] = useState(0);
  const [protocolHasMore, setProtocolHasMore] = useState(false);
  const [packages, setPackages] = useState<SignedPackage[]>([]);
  const [selected, setSelected] = useState<SignedPackage | null>(null);
  const [executionStatus, setExecutionStatus] = useState('');
  const [results, setResults] = useState<LocalResult[]>([]);
  const [outbox, setOutbox] = useState<Outstanding[]>([]);
  const [receipts, setReceipts] = useState<SyncReceipt[]>([]);
  const [attachmentCount, setAttachmentCount] = useState(0);
  const [values, setValues] = useState<Record<string, JsonValue>>({});
  const [correctionReasons, setCorrectionReasons] = useState<Record<string, string>>({});
  const [files, setFiles] = useState<Record<string, File | null>>({});
  const [statusReason, setStatusReason] = useState('');
  const [deviation, setDeviation] = useState({ stepKey: '', description: '', justification: '', impact: '', externalReference: '', dueAt: '' });
  const [conflictVersions, setConflictVersions] = useState<Record<string, string>>({});
  const [conflictReasons, setConflictReasons] = useState<Record<string, string>>({});
  const [search, setSearch] = useState('');
  const [searchResults, setSearchResults] = useState<SearchResult[]>([]);
  const [searchBusy, setSearchBusy] = useState(false);
  const [searchHasMore, setSearchHasMore] = useState(false);
  const searchSequence = useRef(0);
  const searchCursor = useRef<string | null>(null);
  const scannerOpener = useRef<HTMLElement | null>(null);
  const [scanOpen, setScanOpen] = useState(false);
  const [scanStep, setScanStep] = useState<string | null>(null);
  const [showCreate, setShowCreate] = useState(false);
  const [sites, setSites] = useState<Site[]>([]);
  const [templates, setTemplates] = useState<Template[]>([]);
  const [templateOffset, setTemplateOffset] = useState(0);
  const [templateHasMore, setTemplateHasMore] = useState(false);
  const [workflows, setWorkflows] = useState<WorkflowDefinition[]>([]);
  const [workflowOffset, setWorkflowOffset] = useState(0);
  const [workflowHasMore, setWorkflowHasMore] = useState(false);
  const [assets, setAssets] = useState<Asset[]>([]);
  const [assetOffset, setAssetOffset] = useState(0);
  const [assetHasMore, setAssetHasMore] = useState(false);
  const [newProtocol, setNewProtocol] = useState({ siteId: '', templateId: '', assetId: '', workflowId: '', code: '', months: '' });
  const [reportConclusion, setReportConclusion] = useState('');
  const [reportProposal, setReportProposal] = useState<ConclusionProposal | null>(null);
  const [reports, setReports] = useState<Report[]>([]);
  const [reportId, setReportId] = useState('');
  const [signaturePassword, setSignaturePassword] = useState('');
  const [auditEvents, setAuditEvents] = useState<AuditEvent[]>([]);
  const [auditVerification, setAuditVerification] = useState('');

  const t = (key: CopyKey): string => translate(language, key);

  useEffect(() => {
    db.open().then(() => setReady(true)).catch((reason: unknown) => setError(errorMessage(reason)));
  }, [db]);

  useEffect(() => {
    document.documentElement.lang = language;
    localStorage.setItem('qserve.language', language);
  }, [language]);

  useEffect(() => {
    const query = search.trim();
    const sequence = ++searchSequence.current;
    if (!authenticated || !online || query.length < 2) {
      setSearchResults([]);
      setSearchBusy(false);
      setSearchHasMore(false);
      searchCursor.current = null;
      return;
    }
    setSearchBusy(true);
    setSearchHasMore(false);
    searchCursor.current = null;
    const timer = window.setTimeout(() => {
      void session.authorized((token) => apiRequest<SearchResponse>(
        session.baseUrl,
        `/api/search?q=${encodeURIComponent(query)}&limit=100`,
        token,
      )).then((result) => {
        if (sequence !== searchSequence.current) return;
        setSearchResults(result.results);
        setSearchHasMore(result.has_more ?? false);
        searchCursor.current = result.next_after ?? null;
        setSearchBusy(false);
      }).catch((reason: unknown) => {
        if (sequence !== searchSequence.current) return;
        setSearchResults([]);
        setSearchBusy(false);
        setSearchHasMore(false);
        searchCursor.current = null;
        if (reason instanceof OfflineError) {
          session.online = false;
          setOnline(false);
        } else {
          setError(errorMessage(reason));
        }
      });
    }, 300);
    return () => window.clearTimeout(timer);
  }, [authenticated, online, search, session]);

  async function loadMoreSearch(): Promise<void> {
    const query = search.trim();
    const after = searchCursor.current;
    if (!after || searchBusy) return;
    const sequence = ++searchSequence.current;
    setSearchBusy(true);
    setError('');
    try {
      const result = await session.authorized((token) => apiRequest<SearchResponse>(
        session.baseUrl,
        `/api/search?q=${encodeURIComponent(query)}&limit=100&after=${encodeURIComponent(after)}`,
        token,
      ));
      if (sequence !== searchSequence.current) return;
      setSearchResults((current) => {
        const keys = new Set(current.map((item) => `${item.type}:${item.id}`));
        const additions = result.results.filter((item) => {
          const key = `${item.type}:${item.id}`;
          if (keys.has(key)) return false;
          keys.add(key);
          return true;
        });
        return [...current, ...additions];
      });
      setSearchHasMore(result.has_more ?? false);
      searchCursor.current = result.next_after ?? null;
    } catch (reason) {
      if (sequence !== searchSequence.current) return;
      if (reason instanceof OfflineError) {
        session.online = false;
        setOnline(false);
      } else {
        setError(errorMessage(reason));
      }
    } finally {
      if (sequence === searchSequence.current) setSearchBusy(false);
    }
  }

  useEffect(() => {
    let active = true;
    setReportProposal(null);
    if (!selected || !online || executionStatus !== 'report_draft') {
      return () => { active = false; };
    }
    const protocolId = selected.payload.protocol.id;
    void session.authorized((token) => apiRequest<ConclusionProposal>(
      session.baseUrl,
      `/api/reports/protocols/${protocolId}/conclusion?language=${language}`,
      token,
    )).then((proposal) => {
      if (!active) return;
      setReportProposal(proposal);
      setReportConclusion((current) => current.trim() ? current : proposal.label);
    }).catch((reason: unknown) => {
      if (active) setError(errorMessage(reason));
    });
    return () => { active = false; };
  }, [executionStatus, language, online, selected?.payload.protocol.id, session]);

  async function perform(action: () => Promise<void>): Promise<void> {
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

  async function loadLocal(): Promise<void> {
    if (!session.user) return;
    const user = session.requireUser();
    const [stored, events, storedReceipts, attachments] = await Promise.all([
      storedProtocols(session, db),
      db.getOutbox(session.requireKey(), user.id, session.deviceId),
      db.listReceipts(session.requireKey(), user.id, session.deviceId),
      db.listAttachments(user.id, session.deviceId, 'pending'),
    ]);
    setPackages(stored);
    setOutbox(events);
    setReceipts(storedReceipts.sort((a, b) => b.server_time.localeCompare(a.server_time)));
    setAttachmentCount(attachments.length);
    if (selected) {
      const protocolId = selected.payload.protocol.id;
      setResults(await db.listResults(session.requireKey(), user.id, session.deviceId, protocolId));
      setExecutionStatus(await db.getLocalStatus(user.id, session.deviceId, protocolId, selected.payload.protocol.status));
    }
  }

  async function refresh(): Promise<void> {
    if (!session.user) return;
    try {
      const available = await session.authorized((token) => protocolsRequest(session.baseUrl, token, undefined, 0, PAGE_SIZE));
      setProtocols(available);
      setProtocolOffset(available.length);
      setProtocolHasMore(available.length === PAGE_SIZE);
      session.online = true;
      setOnline(true);
    } catch (reason) {
      if (reason instanceof OfflineError) {
        session.online = false;
        setOnline(false);
      } else {
        throw reason;
      }
    }
    await loadLocal();
  }

  async function loadMoreProtocols(): Promise<void> {
    await perform(async () => {
      const page = await session.authorized((token) => protocolsRequest(
        session.baseUrl,
        token,
        undefined,
        protocolOffset,
        PAGE_SIZE,
      ));
      setProtocols((current) => appendUnique(current, page));
      setProtocolOffset((current) => current + page.length);
      setProtocolHasMore(page.length === PAGE_SIZE);
    });
  }

  async function login(mode: LoginMode): Promise<void> {
    await perform(async () => {
      session.baseUrl = baseUrl.replace(/\/+$/, '');
      localStorage.setItem('qserve.server', session.baseUrl);
      if (mode === 'online') await session.loginOnline(username, password, mfaCode);
      else await session.loginOffline(username, password);
      setAuthenticated(true);
      setOnline(session.online);
      setPassword('');
      setMfaCode('');
      if (session.user) setLanguage(session.user.language);
      await refresh();
    });
  }

  async function logout(): Promise<void> {
    await perform(async () => {
      if (session.accessToken) {
        try {
          await session.authorized((token) => apiRequest<void>(session.baseUrl, '/api/auth/logout', token, 'POST'));
        } catch (reason) {
          if (!(reason instanceof OfflineError)) throw reason;
        }
      }
      await session.logout(true);
      setAuthenticated(false);
      setOnline(false);
      setUsername('');
      setPassword('');
      setMfaCode('');
      setMessage('');
      setError('');
      setSelected(null);
      setExecutionStatus('');
      setResults([]);
      setValues({});
      setCorrectionReasons({});
      setFiles({});
      setStatusReason('');
      setDeviation({ stepKey: '', description: '', justification: '', impact: '', externalReference: '', dueAt: '' });
      setConflictVersions({});
      setConflictReasons({});
      setSearch('');
      setSearchResults([]);
      setSearchBusy(false);
      setSearchHasMore(false);
      searchCursor.current = null;
      searchSequence.current += 1;
      setScanOpen(false);
      setScanStep(null);
      setShowCreate(false);
      setSites([]);
      setTemplates([]);
      setTemplateOffset(0);
      setTemplateHasMore(false);
      setWorkflows([]);
      setWorkflowOffset(0);
      setWorkflowHasMore(false);
      setAssets([]);
      setAssetOffset(0);
      setAssetHasMore(false);
      setNewProtocol({ siteId: '', templateId: '', assetId: '', workflowId: '', code: '', months: '' });
      setReportConclusion('');
      setReports([]);
      setReportId('');
      setSignaturePassword('');
      setAuditEvents([]);
      setAuditVerification('');
      setAttachmentCount(0);
      setProtocols([]);
      setProtocolOffset(0);
      setProtocolHasMore(false);
      setPackages([]);
      setOutbox([]);
      setReceipts([]);
      setTab('protocols');
    });
  }

  function openScanner(stepKey: string | null): void {
    scannerOpener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setScanStep(stepKey);
    setScanOpen(true);
  }

  async function openPackage(signed: SignedPackage): Promise<void> {
    const protocolId = signed.payload.protocol.id;
    const user = session.requireUser();
    const storedResults = await db.listResults(session.requireKey(), user.id, session.deviceId, protocolId);
    const initialValues: Record<string, JsonValue> = {};
    for (const step of signed.payload.protocol.content.steps) {
      const latest = storedResults.filter((item) => item.stepKey === step.key && !item.cancelled).sort((a, b) => b.version - a.version)[0];
      if (latest) initialValues[step.key] = latest.value;
      else if (signed.payload.protocol.prefill_values && Object.prototype.hasOwnProperty.call(signed.payload.protocol.prefill_values, step.key)) {
        initialValues[step.key] = signed.payload.protocol.prefill_values[step.key];
      }
    }
    setSelected(signed);
    setResults(storedResults);
    setValues(initialValues);
    setExecutionStatus(await db.getLocalStatus(user.id, session.deviceId, protocolId, signed.payload.protocol.status));
    setReportId('');
    setReportConclusion('');
    setReportProposal(null);
    setReports([]);
    if (online) {
      const reportList = await session.authorized((token) => apiRequest<Report[]>(session.baseUrl, `/api/reports/protocols/${protocolId}`, token));
      setReports(reportList);
      setReportId(reportList[0]?.id ?? '');
    }
    setTab('execution');
  }

  async function download(protocolId: string, open = false): Promise<void> {
    await perform(async () => {
      const signed = await downloadProtocol(session, db, protocolId);
      await loadLocal();
      setMessage(t('saved'));
      if (open) await openPackage(signed);
    });
  }

  function latestResult(stepKey: string): LocalResult | undefined {
    return results.filter((item) => item.stepKey === stepKey && !item.cancelled).sort((a, b) => b.version - a.version)[0];
  }

  async function saveStep(step: ProtocolStep): Promise<void> {
    if (!selected) return;
    await perform(async () => {
      let value = values[step.key] ?? null;
      if (step.type === 'table' && typeof value === 'string') {
        value = JSON.parse(value) as JsonValue;
      }
      const file = files[step.key] ?? null;
      if (step.type === 'photo' || step.type === 'attachment') {
        if (!file) throw new Error(t('required'));
        value = { name: file.name, media_type: file.type || 'application/octet-stream', size: file.size };
      }
      const saved = await saveResult(session, db, selected, step, value, correctionReasons[step.key] || undefined);
      if (file && (step.type === 'photo' || step.type === 'attachment')) await saveAttachment(session, db, selected.payload.protocol.id, saved.result.eventId, file);
      setCorrectionReasons((current) => ({ ...current, [step.key]: '' }));
      setFiles((current) => ({ ...current, [step.key]: null }));
      setMessage(t('resultSaved'));
      await loadLocal();
    });
  }

  async function changeStatus(target: 'in_progress' | 'suspended' | 'results_review'): Promise<void> {
    if (!selected) return;
    await perform(async () => {
      await changeProtocolStatus(session, db, selected, target, statusReason || undefined);
      setExecutionStatus(target);
      setStatusReason('');
      setMessage(t('saved'));
      await loadLocal();
    });
  }

  async function addDeviation(): Promise<void> {
    if (!selected) return;
    await perform(async () => {
      await createDeviation(session, db, selected, {
        stepKey: deviation.stepKey || undefined,
        description: deviation.description,
        justification: deviation.justification,
        impact: deviation.impact ? { note: deviation.impact } : {},
        externalReference: deviation.externalReference || undefined,
        dueAt: deviation.dueAt ? new Date(deviation.dueAt).toISOString() : undefined,
      });
      setDeviation({ stepKey: '', description: '', justification: '', impact: '', externalReference: '', dueAt: '' });
      setMessage(t('saved'));
      await loadLocal();
    });
  }

  async function sync(): Promise<void> {
    await perform(async () => {
      const receipt = await synchronize(session, db);
      setOnline(session.online);
      setMessage(receipt ? `${t('sync')}: ${receipt.status}` : t('saved'));
      await loadLocal();
    });
  }

  async function resolve(eventId: string): Promise<void> {
    await perform(async () => {
      const version = Number(conflictVersions[eventId]);
      if (!Number.isInteger(version) || version < 0) throw new Error(t('required'));
      await resolveConflict(session, db, eventId, version, conflictReasons[eventId]);
      await loadLocal();
    });
  }

  async function cancel(eventId: string): Promise<void> {
    await perform(async () => {
      await cancelConflict(session, db, eventId);
      await loadLocal();
    });
  }

  async function onlineStatus(target: string): Promise<void> {
    if (!selected) return;
    await perform(async () => {
      await session.authorized((token) => apiRequest<Protocol>(session.baseUrl, `/api/protocols/${selected.payload.protocol.id}/status`, token, 'POST', {
        target,
        reason: statusReason || undefined,
        password: signaturePassword || undefined,
        mfa_code: mfaCode || undefined,
      }));
      await db.setLocalStatus(
        session.requireUser().id,
        session.deviceId,
        selected.payload.protocol.id,
        target,
      );
      setExecutionStatus(target);
      setSignaturePassword('');
      setMfaCode('');
      setStatusReason('');
      setMessage(t('saved'));
      await refresh();
    });
  }

  async function generateReport(): Promise<void> {
    if (!selected) return;
    await perform(async () => {
      const report = await session.authorized((token) => apiRequest<Report>(session.baseUrl, `/api/reports/protocols/${selected.payload.protocol.id}`, token, 'POST', { language, conclusion: reportConclusion }));
      setReportId(report.id);
      setExecutionStatus('report_review');
      setReports((current) => [report, ...current.filter((item) => item.id !== report.id)]);
      setMessage(`${t('report')} ${report.id}`);
      await refresh();
    });
  }

  async function downloadReport(kind: 'pdf' | 'dossier'): Promise<void> {
    await perform(async () => {
      const report = reports.find((item) => item.id === reportId);
      if (!report) throw new Error(t('required'));
      if (report.status !== 'approved') throw new Error(t('reportApprovalRequired'));
      const blob = await session.authorized((token) => downloadRequest(session.baseUrl, `/api/reports/${reportId}/${kind === 'pdf' ? 'pdf' : 'dossier'}`, token));
      saveBlob(blob, `qserve-${reportId}.${kind === 'pdf' ? 'pdf' : 'zip'}`);
    });
  }

  async function openCreate(): Promise<void> {
    await perform(async () => {
      const [siteList, templateList, workflowList] = await Promise.all([
        session.authorized((token) => apiRequest<Site[]>(session.baseUrl, '/api/sites', token)),
        session.authorized((token) => apiRequest<Template[]>(session.baseUrl, pagedPath('/api/templates', {}, 0), token)),
        session.authorized((token) => apiRequest<WorkflowDefinition[]>(session.baseUrl, pagedPath('/api/workflows', {}, 0), token)),
      ]);
      setSites(siteList);
      setTemplates(templateList);
      setTemplateOffset(templateList.length);
      setTemplateHasMore(templateList.length === PAGE_SIZE);
      setWorkflows(workflowList);
      setWorkflowOffset(workflowList.length);
      setWorkflowHasMore(workflowList.length === PAGE_SIZE);
      setShowCreate(true);
    });
  }

  async function loadMoreTemplates(): Promise<void> {
    await perform(async () => {
      const page = await session.authorized((token) => apiRequest<Template[]>(
        session.baseUrl,
        pagedPath('/api/templates', {}, templateOffset),
        token,
      ));
      setTemplates((current) => appendUnique(current, page));
      setTemplateOffset((current) => current + page.length);
      setTemplateHasMore(page.length === PAGE_SIZE);
    });
  }

  async function loadMoreWorkflows(): Promise<void> {
    await perform(async () => {
      const page = await session.authorized((token) => apiRequest<WorkflowDefinition[]>(
        session.baseUrl,
        pagedPath('/api/workflows', {}, workflowOffset),
        token,
      ));
      setWorkflows((current) => appendUnique(current, page));
      setWorkflowOffset((current) => current + page.length);
      setWorkflowHasMore(page.length === PAGE_SIZE);
    });
  }

  async function selectSite(siteId: string): Promise<void> {
    setNewProtocol((current) => ({ ...current, siteId, assetId: '' }));
    if (!siteId) {
      setAssets([]);
      setAssetOffset(0);
      setAssetHasMore(false);
      return;
    }
    await perform(async () => {
      const assetList = await session.authorized((token) => apiRequest<Asset[]>(
        session.baseUrl,
        pagedPath('/api/assets', { site_id: siteId }, 0),
        token,
      ));
      setAssets(assetList);
      setAssetOffset(assetList.length);
      setAssetHasMore(assetList.length === PAGE_SIZE);
    });
  }

  async function loadMoreAssets(): Promise<void> {
    await perform(async () => {
      const page = await session.authorized((token) => apiRequest<Asset[]>(
        session.baseUrl,
        pagedPath('/api/assets', { site_id: newProtocol.siteId }, assetOffset),
        token,
      ));
      setAssets((current) => appendUnique(current, page));
      setAssetOffset((current) => current + page.length);
      setAssetHasMore(page.length === PAGE_SIZE);
    });
  }

  async function createProtocol(): Promise<void> {
    await perform(async () => {
      await session.authorized((token) => apiRequest<Protocol>(session.baseUrl, '/api/protocols', token, 'POST', {
        template_id: newProtocol.templateId,
        asset_id: newProtocol.assetId,
        workflow_id: newProtocol.workflowId || undefined,
        code: newProtocol.code || undefined,
        requalification_months: Number(newProtocol.months) || null,
      }));
      setShowCreate(false);
      setNewProtocol({ siteId: '', templateId: '', assetId: '', workflowId: '', code: '', months: '' });
      await refresh();
    });
  }

  async function loadAudit(): Promise<void> {
    await perform(async () => {
      const events = await session.authorized((token) => apiRequest<AuditEvent[]>(session.baseUrl, '/api/audit?limit=100', token));
      setAuditEvents(events);
    });
  }

  async function verifyAudit(): Promise<void> {
    await perform(async () => {
      const result = await session.authorized((token) => apiRequest<{ valid: boolean; events: number }>(session.baseUrl, '/api/audit/verify', token));
      setAuditVerification(`${t('auditValid')}: ${result.valid} (${result.events})`);
    });
  }

  async function exportAudit(): Promise<void> {
    if (!selected) return;
    await perform(async () => {
      const blob = await session.authorized((token) => downloadRequest(session.baseUrl, `/api/audit/export?entity_type=protocol&entity_id=${encodeURIComponent(selected.payload.protocol.id)}`, token));
      saveBlob(blob, `qserve-audit-${selected.payload.protocol.id}.csv`);
    });
  }

  const protocolRows = useMemo(() => {
    const source = online ? protocols : packages.map((item) => item.payload.protocol);
    const query = search.trim().toLowerCase();
    return source.filter((protocol) => !query || `${protocol.code} ${protocol.domain} ${protocol.status} ${protocol.asset_id}`.toLowerCase().includes(query));
  }, [online, protocols, packages, search]);
  const globalSearch = online && search.trim().length >= 2;
  const selectedReport = reports.find((item) => item.id === reportId);
  const reportDownloadReady = selectedReport?.status === 'approved';
  const user = session.user;
  const configuredTransitions = selected?.payload.protocol.workflow_snapshot?.transitions;
  const configuredTargets = configuredTransitions && typeof configuredTransitions === 'object' && !Array.isArray(configuredTransitions) ? configuredTransitions[executionStatus] : null;
  const configuredPermissions = selected?.payload.protocol.workflow_snapshot?.permissions;
  const targets = Array.isArray(configuredTargets)
    ? configuredTargets.filter((target): target is string => typeof target === 'string')
    : DEFAULT_TRANSITIONS[executionStatus] ?? [];
  const onlineTargets = targets.filter((target) => {
    const configured = configuredPermissions && typeof configuredPermissions === 'object' && !Array.isArray(configuredPermissions) ? configuredPermissions[target] : null;
    const permission = typeof configured === 'string' ? configured : STATUS_PERMISSIONS[target] ?? target;
    return Boolean(user && hasPermission(user, permission));
  });
  const pendingCount = outbox.filter((item) => item.status === 'pending' || item.status === 'conflict').length + attachmentCount;
  const conflicts = outbox.filter((item) => item.status === 'conflict');

  if (!ready) return <main className="centered"><h1>QServe</h1><p>Loading…</p></main>;

  if (!authenticated || !user) return <main className="login-shell">
    <section className="login-card">
      <div className="brand-mark">Q</div>
      <h1>QServe</h1>
      <p className="muted">{t('tagline')}</p>
      <label>{t('language')}<select value={language} onChange={(event) => setLanguage(event.target.value as Language)}><option value="fr">Français</option><option value="en">English</option></select></label>
      <h2>{t('loginTitle')}</h2>
      <form onSubmit={(event) => { event.preventDefault(); void login('online'); }}>
        <label>{t('serverUrl')}<input type="url" value={baseUrl} onChange={(event) => setBaseUrl(event.target.value)} placeholder="https://qserve.internal" /></label>
        <label>{t('username')}<input value={username} onChange={(event) => setUsername(event.target.value)} autoComplete="username" required /></label>
        <label>{t('password')}<input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" required /></label>
        <label>{t('mfaCode')}<input value={mfaCode} onChange={(event) => setMfaCode(event.target.value)} autoComplete="one-time-code" placeholder={t('mfaHint')} /></label>
        {error && <p className="error" role="alert">{error}</p>}
        <button type="submit" disabled={busy}>{t('onlineLogin')}</button>
        <button type="button" className="secondary" disabled={busy || !username || !password} onClick={() => void login('offline')}>{t('offlineLogin')}</button>
      </form>
      <p className="muted small">{t('localData')}<br />{t('device')}: {session.deviceId}</p>
    </section>
  </main>;

  return <div className="app-shell">
    <header className="topbar" inert={scanOpen}>
      <div><strong className="brand">QServe</strong><span className="muted"> · {user.display_name}</span></div>
      <div className="topbar-actions"><span className={`badge ${online ? 'ok' : 'warning'}`}>{online ? t('online') : t('offline')}</span><select aria-label={t('language')} value={language} onChange={(event) => setLanguage(event.target.value as Language)}><option value="fr">FR</option><option value="en">EN</option></select><button className="secondary" onClick={() => void logout()} disabled={busy}>{t('logout')}</button></div>
    </header>
    <nav className="tabs" aria-label={t('dashboard')} inert={scanOpen}>
      <button className={tab === 'protocols' ? 'active' : ''} disabled={busy} onClick={() => setTab('protocols')}>{t('protocols')}</button>
      <button className={tab === 'execution' ? 'active' : ''} disabled={busy || !selected} onClick={() => setTab('execution')}>{t('steps')}</button>
      <button className={tab === 'operations' ? 'active' : ''} disabled={busy} onClick={() => setTab('operations')}>{t('operations')}</button>
      <button className={tab === 'workflows' ? 'active' : ''} disabled={busy} onClick={() => setTab('workflows')}>{t('workflows')}</button>
      <button className={tab === 'sync' ? 'active' : ''} disabled={busy} onClick={() => setTab('sync')}>{t('sync')} <span className="count">{pendingCount}</span></button>
      <button className={tab === 'admin' ? 'active' : ''} disabled={busy} onClick={() => setTab('admin')}>{t('administration')}</button>
    </nav>
    <main className="content" inert={busy || scanOpen} aria-busy={busy} onFocusCapture={keepMobileFocusVisible}>
      {error && <p className="error banner" role="alert">{error}</p>}
      {message && <p className="success banner" role="status">{message}</p>}
      {busy && <p className="muted" role="status">…</p>}
      {tab === 'protocols' && <section>
        <div className="section-heading"><div><h1>{t('dashboard')}</h1><p className="muted">{t('localData')}</p></div><div className="button-row"><button className="secondary" onClick={() => void perform(refresh)}>{t('refresh')}</button><button className="secondary" onClick={() => openScanner(null)}>{t('scan')}</button>{hasPermission(user, 'protocol.create') && <button onClick={() => void openCreate()} disabled={!online}>{t('created')}</button>}</div></div>
        <label className="search">{t('search')}<input aria-label={t('search')} value={search} onChange={(event) => setSearch(event.target.value)} placeholder={t('search')} /></label>
        {globalSearch && <section className="panel search-results" aria-live="polite" aria-busy={searchBusy}><h2>{t('searchResults')}</h2>{searchBusy && <p className="muted" role="status">{t('searching')}</p>}{!searchBusy && searchResults.length === 0 && <p className="muted">{t('noSearchResults')}</p>}{searchResults.map((result) => {
          const protocolId = result.type === 'protocol' ? result.id : result.record.protocol_id;
          return <article className="conflict" key={`${result.type}:${result.id}`}><div className="card-title"><strong>{result.code}</strong><span className="badge">{SEARCH_TYPE_LABELS[result.type][language === 'fr' ? 0 : 1]}</span></div><p>{result.label}</p>{protocolId && hasPermission(user, 'protocol.execute') && <div className="button-row"><button onClick={() => void download(protocolId, true)}>{t('open')}</button></div>}</article>;
        })}{searchHasMore && <button className="secondary" disabled={searchBusy} onClick={() => void loadMoreSearch()}>{t('loadMore')}</button>}</section>}
        {showCreate && <form className="panel form-grid" onSubmit={(event) => { event.preventDefault(); void createProtocol(); }}>
          <h2>{t('created')}</h2>
          <label>{t('allSites')}<select value={newProtocol.siteId} onChange={(event) => void selectSite(event.target.value)} required><option value="">—</option>{sites.map((site) => <option key={site.id} value={site.id}>{site.code} — {site.name}</option>)}</select></label>
          <label>{t('template')}<select value={newProtocol.templateId} onChange={(event) => setNewProtocol((current) => ({ ...current, templateId: event.target.value }))} required><option value="">—</option>{templates.filter((template) => template.status === 'effective').map((template) => <option key={template.id} value={template.id}>{template.code} v{template.version}</option>)}</select></label>
          {templateHasMore && <button type="button" className="secondary" onClick={() => void loadMoreTemplates()}>{t('loadMore')}</button>}
          <label>Workflow<select value={newProtocol.workflowId} onChange={(event) => setNewProtocol((current) => ({ ...current, workflowId: event.target.value }))}><option value="">—</option>{workflows.filter((workflow) => workflow.status === 'effective' && workflow.domain === templates.find((template) => template.id === newProtocol.templateId)?.domain && (workflow.site_id === null || workflow.site_id === newProtocol.siteId)).map((workflow) => <option key={workflow.id} value={workflow.id}>{workflow.code} v{workflow.version}</option>)}</select></label>
          {workflowHasMore && <button type="button" className="secondary" onClick={() => void loadMoreWorkflows()}>{t('loadMore')}</button>}
          <label>{t('asset')}<select value={newProtocol.assetId} onChange={(event) => setNewProtocol((current) => ({ ...current, assetId: event.target.value }))} required><option value="">—</option>{assets.map((asset) => <option key={asset.id} value={asset.id}>{asset.code} — {asset.name}</option>)}</select></label>
          {assetHasMore && <button type="button" className="secondary" onClick={() => void loadMoreAssets()}>{t('loadMore')}</button>}
          <label>{t('code')}<input value={newProtocol.code} onChange={(event) => setNewProtocol((current) => ({ ...current, code: event.target.value }))} /></label>
          <label>{language === 'fr' ? 'Requalification (mois, vide = hérité de l’actif)' : 'Requalification (months, empty = inherit from asset)'}<input type="number" min="1" max="120" value={newProtocol.months} onChange={(event) => setNewProtocol((current) => ({ ...current, months: event.target.value }))} /></label>
          <div className="button-row"><button type="submit">{t('create')}</button><button type="button" className="secondary" onClick={() => setShowCreate(false)}>{t('close')}</button></div>
        </form>}
        {!globalSearch && <div className="card-grid">
          {protocolRows.map((protocol) => {
            const signed = packages.find((item) => item.payload.protocol.id === protocol.id);
            return <article className="protocol-card" key={protocol.id}><div className="card-title"><h2>{protocol.code}</h2><span className="badge">{protocol.status}</span></div><p>{t('asset')}: <strong>{protocol.asset_id}</strong></p><p className="muted">{protocol.domain} · v{protocol.version}</p><div className="button-row">{signed ? <button onClick={() => void perform(() => openPackage(signed))}>{t('open')}</button> : <button onClick={() => void download(protocol.id, true)} disabled={!online}>{t('download')}</button>}{signed && online && <button className="secondary" onClick={() => void download(protocol.id)}>{t('refresh')}</button>}</div></article>;
          })}
        </div>}
        {online && protocolHasMore && !globalSearch && <button className="secondary" onClick={() => void loadMoreProtocols()}>{t('loadMore')}</button>}
        {protocolRows.length === 0 && !globalSearch && <p className="empty">{t('noProtocols')}</p>}
      </section>}
      {tab === 'execution' && selected && <section>
        <div className="section-heading"><div><button className="link" onClick={() => setTab('protocols')}>← {t('back')}</button><h1>{selected.payload.protocol.code}</h1><p className="muted">{selected.payload.asset.code} — {selected.payload.asset.name}</p></div><span className="badge warning">{executionStatus}</span></div>
        <div className="panel"><h2>{t('instruments')}</h2>{selected.payload.instruments.length === 0 ? <p>{t('noInstrument')}</p> : <ul>{selected.payload.instruments.map((instrument) => <li key={instrument.id}>{instrument.code} — {instrument.name} · {t('validUntil')} {displayDate(instrument.calibration_valid_until, language)}</li>)}</ul>}</div>
        <div className="button-row execution-actions">{executionStatus === 'approved' && <button onClick={() => void changeStatus('in_progress')}>{t('startExecution')}</button>}{executionStatus === 'in_progress' && <><button className="secondary" onClick={() => void changeStatus('suspended')}>{t('suspend')}</button><button onClick={() => void changeStatus('results_review')}>{t('reviewResults')}</button></>}{executionStatus === 'suspended' && <button onClick={() => void changeStatus('in_progress')}>{t('startExecution')}</button>}<input value={statusReason} onChange={(event) => setStatusReason(event.target.value)} placeholder={t('reason')} aria-label={t('reason')} /></div>
        <h2>{t('steps')}</h2>
        <div className="steps">{selected.payload.protocol.content.steps.map((step, index) => {
          const latest = latestResult(step.key);
          const value = values[step.key] ?? null;
          const acceptance = value === null || value === '' ? 'not_applicable' : evaluateAcceptance(step.acceptance, value);
          return <article className="step-card" key={step.key}><div className="card-title"><h3>{index + 1}. {step.labels[language]}</h3><span className={`badge ${acceptance === 'conformant' ? 'ok' : acceptance === 'non_conformant' ? 'danger' : ''}`}>{acceptance}</span></div><p className="muted">{step.key}{step.requires_second_operator ? ' · second operator' : ''}</p>
            {step.type === 'boolean' ? <label className="check"><input type="checkbox" checked={value === true} onChange={(event) => setValues((current) => ({ ...current, [step.key]: event.target.checked }))} />{step.labels[language]}</label> : step.type === 'photo' || step.type === 'attachment' ? <label>{t('attachFile')}<input type="file" accept={step.type === 'photo' ? 'image/*' : '.csv,.xml,.json,.pdf,.png,.jpg,.jpeg,.txt'} capture={step.type === 'photo' ? 'environment' : undefined} onChange={(event) => setFiles((current) => ({ ...current, [step.key]: event.target.files?.[0] ?? null }))} />{files[step.key] && <span>{files[step.key]?.name}</span>}</label> : step.type === 'list' ? <label>{step.labels[language]}<select value={typeof value === 'string' ? value : ''} onChange={(event) => setValues((current) => ({ ...current, [step.key]: event.target.value }))}><option value="">—</option>{step.options?.map((option) => <option key={option.value} value={option.value}>{option.labels[language]}</option>)}</select></label> : step.type === 'table' ? <label>{step.labels[language]}<textarea value={typeof value === 'string' ? value : value === null ? '' : JSON.stringify(value)} onChange={(event) => setValues((current) => ({ ...current, [step.key]: event.target.value }))} /></label> : <label>{step.labels[language]}<input type={step.type === 'number' ? 'number' : step.type === 'date' ? 'date' : 'text'} step="any" value={typeof value === 'string' || typeof value === 'number' ? value : ''} onChange={(event) => setValues((current) => ({ ...current, [step.key]: step.type === 'number' ? (event.target.value === '' ? null : Number(event.target.value)) : event.target.value }))} /></label>}
            <div className="button-row"><button className="secondary" onClick={() => openScanner(step.key)}>{t('scan')}</button><button onClick={() => void saveStep(step)} disabled={executionStatus !== 'in_progress'}>{t('saveResult')}</button></div>
            {latest && <div className="result-meta"><label>{t('correctionReason')}<input value={correctionReasons[step.key] ?? ''} onChange={(event) => setCorrectionReasons((current) => ({ ...current, [step.key]: event.target.value }))} /></label><p className="muted">v{latest.version} · {latest.synced ? t('online') : t('pending')} {latest.conflict ? `· ${t('conflicts')}` : ''}</p></div>}
          </article>;
        })}</div>
        <form className="panel" onSubmit={(event) => { event.preventDefault(); void addDeviation(); }}><h2>{t('deviation')}</h2><div className="form-grid"><label>{t('steps')}<select value={deviation.stepKey} onChange={(event) => setDeviation((current) => ({ ...current, stepKey: event.target.value }))}><option value="">—</option>{selected.payload.protocol.content.steps.map((step) => <option key={step.key} value={step.key}>{step.labels[language]}</option>)}</select></label><label>{t('externalReference')}<input value={deviation.externalReference} onChange={(event) => setDeviation((current) => ({ ...current, externalReference: event.target.value }))} /></label><label>{t('dueAt')}<input type="datetime-local" value={deviation.dueAt} onChange={(event) => setDeviation((current) => ({ ...current, dueAt: event.target.value }))} /></label><label className="wide">{t('description')}<textarea required minLength={3} value={deviation.description} onChange={(event) => setDeviation((current) => ({ ...current, description: event.target.value }))} /></label><label className="wide">{t('justification')}<textarea required minLength={3} value={deviation.justification} onChange={(event) => setDeviation((current) => ({ ...current, justification: event.target.value }))} /></label><label className="wide">{t('impact')}<textarea value={deviation.impact} onChange={(event) => setDeviation((current) => ({ ...current, impact: event.target.value }))} /></label></div><button type="submit">{t('addDeviation')}</button></form>
        <div className="panel"><h2>{t('onlineActions')}</h2><p className="muted">{t('onlineOnly')}</p><div className="form-grid"><label>{t('signaturePassword')}<input type="password" value={signaturePassword} onChange={(event) => setSignaturePassword(event.target.value)} autoComplete="current-password" /></label><label>{t('mfaCode')}<input value={mfaCode} onChange={(event) => setMfaCode(event.target.value)} autoComplete="one-time-code" placeholder={t('mfaHint')} /></label>{reportProposal && <p className="muted" role="status">{t('proposedConclusion')}: <strong>{reportProposal.label}</strong></p>}<label>{t('conclusion')}<textarea value={reportConclusion} onChange={(event) => setReportConclusion(event.target.value)} /></label><label>{t('report')}<select value={reportId} onChange={(event) => setReportId(event.target.value)}><option value="">—</option>{reports.map((report) => <option key={report.id} value={report.id}>v{report.version} · {report.status} · {report.id}</option>)}</select></label></div>{reportId && !reportDownloadReady && <p className="muted">{t('reportApprovalRequired')}</p>}<div className="button-row">{online && <>{onlineTargets.map((target) => <button key={target} className="secondary" onClick={() => void onlineStatus(target)}>{target}</button>)}{hasPermission(user, 'report.submit') && <button onClick={() => void generateReport()} disabled={!reportConclusion || executionStatus !== 'report_draft'}>{t('generateReport')}</button>}<button className="secondary" onClick={() => void downloadReport('pdf')} disabled={!reportDownloadReady}>{t('downloadReport')}</button><button className="secondary" onClick={() => void downloadReport('dossier')} disabled={!reportDownloadReady}>{t('downloadDossier')}</button></>}</div></div>
        {online && hasPermission(user, 'inspection.read') && <Suspense fallback={<p className="muted">Loading…</p>}><TraceabilityPanel session={session} online={online} language={language} protocolId={selected.payload.protocol.id} /></Suspense>}
      </section>}
      {tab === 'operations' && <Suspense fallback={<p className="muted">Loading…</p>}><OperationsPanel session={session} online={online} language={language} protocolId={selected?.payload.protocol.id ?? null} /></Suspense>}
      {tab === 'workflows' && <Suspense fallback={<p className="muted">Loading…</p>}><WorkflowPanel session={session} online={online} language={language} protocolId={selected?.payload.protocol.id ?? null} /></Suspense>}
      {tab === 'sync' && <section><div className="section-heading"><h1>{t('sync')}</h1><button onClick={() => void sync()} disabled={!online || conflicts.length > 0}>{t('syncNow')}</button></div><p className="muted">{pendingCount} {t('pending')} · {t('device')} {session.deviceId}</p><div className="panel"><h2>{t('conflicts')}</h2>{conflicts.length === 0 ? <p>—</p> : conflicts.map((record) => <div className="conflict" key={record.event.id}><strong>{record.event.entity_type}</strong><code>{record.event.id}</code><p className="muted">{t('version')} de base: {record.event.base_version}</p><div className="form-grid"><label>{t('currentVersion')}<input type="number" min="0" value={conflictVersions[record.event.id] ?? ''} onChange={(event) => setConflictVersions((current) => ({ ...current, [record.event.id]: event.target.value }))} /></label><label>{t('reason')}<input value={conflictReasons[record.event.id] ?? ''} onChange={(event) => setConflictReasons((current) => ({ ...current, [record.event.id]: event.target.value }))} /></label></div><div className="button-row"><button onClick={() => void resolve(record.event.id)}>{t('resolve')}</button><button className="secondary" onClick={() => void cancel(record.event.id)}>{t('cancel')}</button></div></div>)}</div><div className="panel"><h2>{t('event')}</h2>{outbox.length === 0 ? <p>—</p> : <ul>{outbox.map((record) => <li key={record.event.id}><span className={`badge ${record.status === 'conflict' ? 'danger' : 'warning'}`}>{record.status}</span> {record.event.entity_type} · {record.event.entity_id} · v{record.event.base_version}</li>)}</ul>}</div><div className="panel"><h2>{t('lastSync')}</h2>{receipts.length === 0 ? <p>{t('noReceipt')}</p> : receipts.map((receipt) => <div key={receipt.batch_id} className="receipt"><strong>{receipt.status}</strong><span>{displayDate(receipt.server_time, language)}</span><code>{receipt.batch_id}</code><span>{receipt.accepted_event_ids.length} ✓</span></div>)}</div></section>}
      {tab === 'admin' && <section><div className="section-heading"><h1>{t('administration')}</h1><div className="button-row">{hasPermission(user, 'audit.read') && <button className="secondary" onClick={() => void loadAudit()} disabled={!online}>{t('audit')}</button>}{hasPermission(user, 'quality.audit.verify') && <button className="secondary" onClick={() => void verifyAudit()} disabled={!online}>{t('verifyAudit')}</button>}{hasPermission(user, 'audit.read') && <button className="secondary" onClick={() => void exportAudit()} disabled={!online || !selected}>{t('exportAudit')}</button>}</div></div>{auditVerification && <p className="success">{auditVerification}</p>}<div className="panel"><h2>{t('audit')}</h2>{auditEvents.length === 0 ? <p>—</p> : <div className="table-scroll"><table><thead><tr><th>Date</th><th>Action</th><th>Entity</th><th>User</th><th>Hash</th></tr></thead><tbody>{auditEvents.map((event) => <tr key={event.id}><td>{displayDate(event.occurred_at, language)}</td><td>{event.action}</td><td>{event.entity_type}/{event.entity_id}</td><td>{event.user_id}</td><td><code>{event.hash.slice(0, 12)}…</code></td></tr>)}</tbody></table></div>}</div><Suspense fallback={<p className="muted">Loading…</p>}><MfaPanel session={session} online={online} language={language} onVaultInvalidated={() => void logout()} /></Suspense></section>}
    </main>
    {scanOpen && <Suspense fallback={<p className="muted">Loading…</p>}><Scanner opener={scannerOpener.current} hint={t('scanHint')} errorLabel={t('cameraError')} closeLabel={t('close')} onClose={() => setScanOpen(false)} onScan={(value) => { if (scanStep) setValues((current) => ({ ...current, [scanStep]: value })); else setSearch(value); }} /></Suspense>}
  </div>;
}
