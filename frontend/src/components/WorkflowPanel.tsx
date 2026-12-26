import { useEffect, useState, type FormEvent } from 'react';
import { apiRequest } from '../lib/api';
import type { SessionManager } from '../lib/session';
import { displayDate, errorMessage, hasPermission } from '../lib/ui';
import { PAGE_SIZE, appendUnique, pagedPath } from '../lib/pagination';
import type { Language } from '../i18n';
import type { JsonValue, Site, WorkflowDefinition, WorkflowTask } from '../types';

interface Props {
  session: SessionManager;
  online: boolean;
  language: Language;
  protocolId: string | null;
}

const DEFAULT_DEFINITION = JSON.stringify({
  transitions: {
    draft: ['in_review'],
    in_review: ['approved', 'draft'],
    approved: ['effective'],
    effective: ['retired'],
  },
  permissions: {
    in_review: 'workflow.review.submit',
    draft: 'workflow.review.return',
    approved: 'quality.workflow.approve',
    effective: 'quality.workflow.effective',
    retired: 'quality.workflow.retire',
  },
  tasks: [{
    key: 'qa-review',
    stage: 'in_review',
    mode: 'sequential',
    assignee_roles: ['aq'],
    required: true,
    delegable: true,
    signature_required: true,
    due_days: 5,
  }],
}, null, 2);

const TRANSITIONS: Record<string, string[]> = {
  draft: ['in_review'],
  in_review: ['approved', 'draft'],
  approved: ['effective'],
  effective: ['retired'],
  retired: [],
};

const TARGET_PERMISSIONS: Record<string, string> = {
  draft: 'workflow.review.return',
  in_review: 'workflow.review.submit',
  approved: 'quality.workflow.approve',
  effective: 'quality.workflow.effective',
  retired: 'quality.workflow.retire',
};

function text(language: Language, fr: string, en: string): string {
  return language === 'fr' ? fr : en;
}

function isOverdue(task: WorkflowTask): boolean {
  return task.status === 'pending' && task.due_at !== null && Number.isFinite(Date.parse(task.due_at)) && Date.parse(task.due_at) <= Date.now();
}

export default function WorkflowPanel({ session, online, language, protocolId }: Props) {
  const user = session.requireUser();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [workflows, setWorkflows] = useState<WorkflowDefinition[]>([]);
  const [workflowOffset, setWorkflowOffset] = useState(0);
  const [workflowHasMore, setWorkflowHasMore] = useState(false);
  const [tasks, setTasks] = useState<WorkflowTask[]>([]);
  const [myTasks, setMyTasks] = useState<WorkflowTask[]>([]);
  const [myTaskOffset, setMyTaskOffset] = useState(0);
  const [myTaskHasMore, setMyTaskHasMore] = useState(false);
  const [sites, setSites] = useState<Site[]>([]);
  const [code, setCode] = useState('');
  const [domain, setDomain] = useState('equipment');
  const [siteId, setSiteId] = useState('');
  const [definition, setDefinition] = useState(DEFAULT_DEFINITION);
  const [reason, setReason] = useState('');
  const [password, setPassword] = useState('');
  const [mfaCode, setMfaCode] = useState('');
  const [taskReasons, setTaskReasons] = useState<Record<string, string>>({});
  const [delegates, setDelegates] = useState<Record<string, { assigneeId: string; reason: string }>>({});

  async function run(action: () => Promise<void>): Promise<void> {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      await action();
    } catch (reasonValue) {
      setError(errorMessage(reasonValue));
    } finally {
      setBusy(false);
    }
  }

  async function load(): Promise<void> {
    await session.authorized(async (token) => {
      const [workflowList, siteList, taskList, myTaskList] = await Promise.all([
        apiRequest<WorkflowDefinition[]>(session.baseUrl, pagedPath('/api/workflows', {}, 0), token),
        apiRequest<Site[]>(session.baseUrl, '/api/sites', token),
        protocolId ? apiRequest<WorkflowTask[]>(session.baseUrl, `/api/tasks?protocol_id=${encodeURIComponent(protocolId)}`, token) : Promise.resolve([]),
        hasPermission(user, 'task.complete') ? apiRequest<WorkflowTask[]>(session.baseUrl, pagedPath('/api/tasks', {}, 0), token) : Promise.resolve([]),
      ]);
      setWorkflows(workflowList);
      setWorkflowOffset(workflowList.length);
      setWorkflowHasMore(workflowList.length === PAGE_SIZE);
      setSites(siteList);
      setTasks(taskList);
      setMyTasks(myTaskList);
      setMyTaskOffset(myTaskList.length);
      setMyTaskHasMore(myTaskList.length === PAGE_SIZE);
    });
  }

  async function loadMoreWorkflows(): Promise<void> {
    const page = await session.authorized((token) => apiRequest<WorkflowDefinition[]>(
      session.baseUrl,
      pagedPath('/api/workflows', {}, workflowOffset),
      token,
    ));
    setWorkflows((current) => appendUnique(current, page));
    setWorkflowOffset((current) => current + page.length);
    setWorkflowHasMore(page.length === PAGE_SIZE);
  }

  async function loadMoreMyTasks(): Promise<void> {
    const page = await session.authorized((token) => apiRequest<WorkflowTask[]>(
      session.baseUrl,
      pagedPath('/api/tasks', {}, myTaskOffset),
      token,
    ));
    setMyTasks((current) => appendUnique(current, page));
    setMyTaskOffset((current) => current + page.length);
    setMyTaskHasMore(page.length === PAGE_SIZE);
  }

  async function evaluateReminders(): Promise<void> {
    await run(async () => {
      const result = await session.authorized((token) => apiRequest<{ candidates: number; notifications_created: number }>(
        session.baseUrl,
        '/api/tasks/reminders/evaluate?days=0',
        token,
        'POST',
        {},
      ));
      setMessage(text(language, `${result.notifications_created} rappel(s) créé(s) sur ${result.candidates} tâche(s).`, `${result.notifications_created} reminder(s) created for ${result.candidates} task(s).`));
    });
  }

  useEffect(() => {
    if (online) void run(load);
    else {
      setWorkflows([]);
      setWorkflowOffset(0);
      setWorkflowHasMore(false);
      setTasks([]);
      setMyTasks([]);
      setMyTaskOffset(0);
      setMyTaskHasMore(false);
    }
  }, [online, protocolId]);

  async function createWorkflow(event: FormEvent): Promise<void> {
    event.preventDefault();
    await run(async () => {
      const parsed = JSON.parse(definition) as Record<string, JsonValue>;
      await session.authorized((token) => apiRequest(session.baseUrl, '/api/workflows', token, 'POST', {
        code,
        domain,
        site_id: siteId || null,
        definition: parsed,
      }));
      setCode('');
      await load();
      setMessage(text(language, 'Workflow créé en brouillon', 'Workflow created as draft'));
    });
  }

  async function changeStatus(workflowId: string, target: string): Promise<void> {
    await run(async () => {
      await session.authorized((token) => apiRequest(session.baseUrl, `/api/workflows/${workflowId}/status`, token, 'POST', {
        target,
        reason: reason || undefined,
        password: password || undefined,
        mfa_code: mfaCode || undefined,
      }));
      setPassword('');
      setMfaCode('');
      setReason('');
      await load();
      setMessage(text(language, `Transition ${target} enregistrée`, `Transition ${target} saved`));
    });
  }

  async function completeTask(taskId: string): Promise<void> {
    await run(async () => {
      await session.authorized((token) => apiRequest(session.baseUrl, `/api/tasks/${taskId}/complete`, token, 'POST', {
        reason: taskReasons[taskId] || undefined,
        password: password || undefined,
        mfa_code: mfaCode || undefined,
      }));
      setPassword('');
      setMfaCode('');
      await load();
      setMessage(text(language, 'Tâche terminée', 'Task completed'));
    });
  }

  async function delegateTask(taskId: string): Promise<void> {
    await run(async () => {
      const delegation = delegates[taskId];
      if (!delegation) return;
      await session.authorized((token) => apiRequest(session.baseUrl, `/api/tasks/${taskId}/delegate`, token, 'POST', {
        assignee_id: delegation.assigneeId,
        reason: delegation.reason,
      }));
      await load();
      setMessage(text(language, 'Tâche déléguée', 'Task delegated'));
    });
  }

  return <section>
    <div className="section-heading"><div><h1>{text(language, 'Workflows et tâches', 'Workflows and tasks')}</h1><p className="muted">{text(language, 'Définitions versionnées, reviews séquentielles ou parallèles et signatures', 'Versioned definitions, sequential or parallel reviews and signatures')}</p></div><div className="button-row">{hasPermission(user, 'notification.create') && <button className="secondary" disabled={!online || busy} onClick={() => void evaluateReminders()}>{text(language, 'Évaluer les rappels', 'Evaluate reminders')}</button>}<button className="secondary" disabled={!online || busy} onClick={() => void run(load)}>{text(language, 'Actualiser', 'Refresh')}</button></div></div>
    {error && <p className="error banner" role="alert">{error}</p>}
    {message && <p className="success banner" role="status">{message}</p>}
    {!online && <p className="empty">{text(language, 'Les workflows et signatures de tâches sont disponibles uniquement en ligne.', 'Workflows and task signatures are available online only.')}</p>}

    {hasPermission(user, 'task.complete') && <div className="panel"><h2>{text(language, 'Mes tâches', 'My tasks')}</h2><p className="muted">{text(language, 'Traitez les actions en retard en priorité, puis les échéances les plus proches.', 'Address overdue actions first, then the nearest due dates.')}</p>{myTasks.length === 0 ? <p>—</p> : myTasks.map((task) => <article className="conflict" key={task.id}><div className="card-title"><strong><span>{task.protocol_code ?? task.protocol_id}</span> · {task.step_key}</strong><span className={`badge ${isOverdue(task) ? 'danger' : 'warning'}`}>{isOverdue(task) ? text(language, 'En retard', 'Overdue') : task.status}</span></div><p className="muted">{task.stage} · {text(language, 'Échéance', 'Due')}: {displayDate(task.due_at, language)}</p><div className="form-grid"><label>{text(language, 'Motif de complétion', 'Completion reason')}<input value={taskReasons[task.id] ?? ''} onChange={(event) => setTaskReasons((current) => ({ ...current, [task.id]: event.target.value }))} /></label><label>{text(language, 'Mot de passe / MFA', 'Password / MFA')}<input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" /></label><label>MFA<input value={mfaCode} onChange={(event) => setMfaCode(event.target.value)} autoComplete="one-time-code" /></label></div><div className="button-row"><button disabled={!online || busy || task.status !== 'pending'} onClick={() => void completeTask(task.id)}>{text(language, 'Traiter cette tâche', 'Complete this task')}{task.signature_required ? ' + signature' : ''}</button></div></article>)}{myTaskHasMore && <button className="secondary" disabled={!online || busy} onClick={() => void run(loadMoreMyTasks)}>{text(language, 'Charger 100 de plus', 'Load 100 more')}</button>}</div>}

    {hasPermission(user, 'workflow.create') && <form className="panel" onSubmit={(event) => void createWorkflow(event)}><h2>{text(language, 'Nouvelle définition', 'New definition')}</h2><div className="form-grid"><label>{text(language, 'Code', 'Code')}<input required value={code} onChange={(event) => setCode(event.target.value)} /></label><label>{text(language, 'Domaine', 'Domain')}<input required value={domain} onChange={(event) => setDomain(event.target.value)} /></label><label>{text(language, 'Site (vide = global)', 'Site (empty = global)')}<select value={siteId} onChange={(event) => setSiteId(event.target.value)}><option value="">—</option>{sites.map((site) => <option key={site.id} value={site.id}>{site.code} — {site.name}</option>)}</select></label><label className="wide">Definition JSON<textarea className="code-input" required value={definition} onChange={(event) => setDefinition(event.target.value)} /></label></div><button type="submit" disabled={!online || busy}>{text(language, 'Créer le brouillon', 'Create draft')}</button></form>}

    <div className="panel"><h2>{text(language, 'Définitions', 'Definitions')}</h2>{workflowHasMore && <button className="secondary" disabled={!online || busy} onClick={() => void run(loadMoreWorkflows)}>{text(language, 'Charger 100 de plus', 'Load 100 more')}</button>}{workflows.map((workflow) => <article className="conflict" key={workflow.id}><div className="card-title"><strong>{workflow.code} v{workflow.version}</strong><span className="badge">{workflow.status}</span></div><p className="muted">{workflow.domain} · {workflow.site_id ?? 'Global'} · {displayDate(workflow.updated_at, language)}</p><code>{workflow.content_hash}</code><details><summary>Definition</summary><pre className="data-preview">{JSON.stringify(workflow.definition, null, 2)}</pre></details><div className="form-grid"><label>{text(language, 'Motif', 'Reason')}<input value={reason} onChange={(event) => setReason(event.target.value)} /></label><label>{text(language, 'Mot de passe de signature', 'Signature password')}<input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" /></label><label>MFA<input value={mfaCode} onChange={(event) => setMfaCode(event.target.value)} autoComplete="one-time-code" /></label></div><div className="button-row">{(TRANSITIONS[workflow.status] ?? []).filter((target) => hasPermission(user, TARGET_PERMISSIONS[target] ?? target)).map((target) => <button key={target} className="secondary" disabled={!online || busy} onClick={() => void changeStatus(workflow.id, target)}>{target}</button>)}</div></article>)}</div>

    <div className="panel"><h2>{text(language, 'Tâches du protocole ouvert', 'Open protocol tasks')}</h2>{!protocolId ? <p className="muted">{text(language, 'Ouvrez un protocole pour afficher ses tâches.', 'Open a protocol to display its tasks.')}</p> : tasks.length === 0 ? <p>—</p> : tasks.map((task) => <article className="conflict" key={task.id}><div className="card-title"><strong>{task.stage} / {task.step_key}</strong><span className={`badge ${task.status === 'completed' ? 'ok' : 'warning'}`}>{task.status}</span></div><p className="muted">{task.mode} · position {task.position} · {text(language, 'assigné à', 'assigned to')} {task.assignee_id}</p><p className="muted">{text(language, 'Échéance', 'Due')}: {displayDate(task.due_at, language)} · v{task.version}</p>{hasPermission(user, 'task.complete') && (task.assignee_id === user.id || hasPermission(user, 'task.admin')) && <><div className="form-grid"><label>{text(language, 'Motif de complétion', 'Completion reason')}<input value={taskReasons[task.id] ?? ''} onChange={(event) => setTaskReasons((current) => ({ ...current, [task.id]: event.target.value }))} /></label><label>{text(language, 'Mot de passe / MFA', 'Password / MFA')}<input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" /></label><label>MFA<input value={mfaCode} onChange={(event) => setMfaCode(event.target.value)} autoComplete="one-time-code" /></label></div><div className="button-row"><button disabled={!online || busy || task.status !== 'pending'} onClick={() => void completeTask(task.id)}>{text(language, 'Terminer', 'Complete')}{task.signature_required ? ' + signature' : ''}</button></div>{task.status === 'pending' && task.delegable && <div className="form-grid"><label>{text(language, 'Nouvel assigné (user ID)', 'New assignee (user ID)')}<input value={delegates[task.id]?.assigneeId ?? ''} onChange={(event) => setDelegates((current) => ({ ...current, [task.id]: { assigneeId: event.target.value, reason: current[task.id]?.reason ?? '' } }))} /></label><label>{text(language, 'Motif de délégation', 'Delegation reason')}<input value={delegates[task.id]?.reason ?? ''} onChange={(event) => setDelegates((current) => ({ ...current, [task.id]: { assigneeId: current[task.id]?.assigneeId ?? '', reason: event.target.value } }))} /></label></div>}{task.status === 'pending' && task.delegable && <button className="secondary" disabled={!online || busy} onClick={() => void delegateTask(task.id)}>{text(language, 'Déléguer', 'Delegate')}</button>}</>}</article>)}</div>
  </section>;
}
