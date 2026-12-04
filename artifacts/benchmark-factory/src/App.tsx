import { useMemo, useState, type FormEvent, type ReactNode } from 'react';
import { QueryClient, QueryClientProvider, useQueryClient } from '@tanstack/react-query';
import {
  Activity, ArrowDownToLine, ArrowRight, BookOpen, Check, CheckCircle2,
  CircleHelp, Clock3, Command, Database, FileCode2, FolderGit2,
  GitCommitHorizontal, GitPullRequest, LayoutDashboard, LoaderCircle,
  Menu, Plus, RefreshCw, Search, Settings2, ShieldCheck, SlidersHorizontal,
  Sparkles, X, XCircle,
} from 'lucide-react';
import { Link, Route, Switch, useLocation } from 'wouter';
import {
  getGetFactoryOverviewQueryKey,
  getGetFactorySettingsQueryKey,
  getListFactoryDiagnosticsQueryKey,
  getListFactoryPatternsQueryKey,
  getListFactoryRepositoriesQueryKey,
  getListFactoryTasksQueryKey,
  useCreateFactoryDiagnostic,
  useCreateFactoryPattern,
  useExportFactoryCandidates,
  useGetFactoryOverview,
  useGetFactorySettings,
  useListFactoryDiagnostics,
  useListFactoryPatterns,
  useListFactoryRepositories,
  useListFactoryTasks,
  useReviewFactoryTask,
  useScanFactoryRepositories,
  useUpdateFactorySettings,
} from '@workspace/api-client-react';
import type { FactoryTask } from '@workspace/api-client-react';

const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: 15_000, retry: 1 } } });

const navItems = [
  { href: '/', label: 'Overview', icon: LayoutDashboard },
  { href: '/tasks', label: 'Candidate review', icon: GitPullRequest },
  { href: '/memory', label: 'Review memory', icon: BookOpen },
  { href: '/settings', label: 'Settings', icon: Settings2 },
];
const categories = ['fairness', 'anti_cheat', 'benchmark_quality', 'scope'] as const;
type Category = typeof categories[number];
type TaskStatus = 'needs_review' | 'accepted' | 'rejected';

function AppShell({ children }: { children: ReactNode }) {
  const [path] = useLocation();
  const [mobileOpen, setMobileOpen] = useState(false);
  const current = navItems.find((item) => item.href === path);
  return (
    <div className="app-shell">
      <aside className={`sidebar ${mobileOpen ? 'sidebar-open' : ''}`}>
        <Link href="/" className="brand" onClick={() => setMobileOpen(false)}>
          <span className="brand-mark"><Command size={18} strokeWidth={2.3} /></span>
          <span className="brand-copy"><strong>Benchmark</strong><small>FACTORY / OPERATOR</small></span>
        </Link>
        <div className="side-label">WORKSPACE</div>
        <nav aria-label="Main navigation" className="side-nav">
          {navItems.map(({ href, label, icon: Icon }) => (
            <Link key={href} href={href} onClick={() => setMobileOpen(false)} className={`nav-link ${path === href ? 'active' : ''}`} data-testid={`link-${label.toLowerCase().replaceAll(' ', '-')}`}>
              <Icon size={17} /><span>{label}</span>{href === '/tasks' && <span className="nav-pip" />}
            </Link>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <div className="safety-card">
            <div className="safety-icon"><ShieldCheck size={17} /></div>
            <strong>Human-reviewed by design</strong>
            <p>Mined commits are inspected as metadata only. Nothing is executed here.</p>
          </div>
          <div className="operator"><span className="operator-avatar">BF</span><div><strong>Maintainer console</strong><small>Sign-in not configured</small></div><span className="operator-dot" /></div>
        </div>
      </aside>
      {mobileOpen && <button aria-label="Close navigation" className="mobile-backdrop" onClick={() => setMobileOpen(false)} />}
      <div className="work-area">
        <header className="topbar">
          <button className="mobile-menu icon-button" aria-label="Open navigation" onClick={() => setMobileOpen(true)}><Menu size={19} /></button>
          <div className="crumb"><span>Factory</span><span className="crumb-slash">/</span><strong>{current?.label ?? 'Workspace'}</strong></div>
          <div className="topbar-right"><span className="system-status"><i /> SYSTEM READY</span><span className="topbar-divider" /><span className="topbar-date">AUTH NOT CONFIGURED</span></div>
        </header>
        <main className="main-content">{children}</main>
        <footer className="app-footer"><span>BENCHMARK FACTORY <b>·</b> REVIEW CONSOLE</span><span>No sign-in protection · keep private and do not publish yet.</span></footer>
      </div>
    </div>
  );
}

function PageHeading({ eyebrow, title, description, action }: { eyebrow: string; title: string; description: string; action?: ReactNode }) {
  return <div className="page-heading"><div><div className="eyebrow">{eyebrow}</div><h1>{title}</h1><p>{description}</p></div>{action && <div className="heading-action">{action}</div>}</div>;
}
function Button({ children, onClick, variant = 'primary', disabled, type = 'button', testId }: { children: ReactNode; onClick?: () => void; variant?: 'primary'|'secondary'|'quiet'|'danger'; disabled?: boolean; type?: 'button'|'submit'; testId?: string }) {
  return <button type={type} data-testid={testId} className={`button button-${variant}`} onClick={onClick} disabled={disabled}>{children}</button>;
}
function QueryError({ retry, message = 'We could not load this view.' }: { retry: () => void; message?: string }) {
  return <div className="empty-state error-state"><div className="empty-icon"><CircleHelp size={21} /></div><strong>Connection interrupted</strong><p>{message}</p><Button variant="secondary" onClick={retry}><RefreshCw size={14} /> Try again</Button></div>;
}
function SkeletonRows({ count = 4 }: { count?: number }) {
  return <div className="skeleton-list" aria-label="Loading"><span className="sr-only">Loading records</span>{Array.from({ length: count }, (_, i) => <div className="skeleton-row" key={i}><i /><span /><b /></div>)}</div>;
}
function StatusPill({ status }: { status: string }) {
  const title = status === 'needs_review' ? 'Needs review' : status[0].toUpperCase() + status.slice(1);
  return <span className={`status-pill status-${status}`}><i />{title}</span>;
}
function formatDate(value?: string | null) {
  if (!value) return 'Not scanned yet';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', year: 'numeric' }).format(date);
}
function shortCommit(value: string) { return value.slice(0, 8); }

function OverviewPage() {
  const queryClient = useQueryClient();
  const overview = useGetFactoryOverview();
  const repositories = useListFactoryRepositories();
  const settings = useGetFactorySettings();
  const scan = useScanFactoryRepositories();
  const [scanMessage, setScanMessage] = useState('');
  const refresh = () => { void overview.refetch(); void repositories.refetch(); };
  const runScan = () => scan.mutate(undefined, { onSuccess: (result) => {
    setScanMessage(`${result.candidatesAdded} new candidate${result.candidatesAdded === 1 ? '' : 's'} · ${result.commitsInspected} commits inspected`);
    void queryClient.invalidateQueries({ queryKey: getGetFactoryOverviewQueryKey() });
    void queryClient.invalidateQueries({ queryKey: getListFactoryRepositoriesQueryKey() });
    void queryClient.invalidateQueries({ queryKey: getListFactoryTasksQueryKey() });
  } });
  const data = overview.data;
  return <div className="page-enter">
    <PageHeading eyebrow="CONTROL ROOM / 01" title="Overview" description="A traceable view of mined commits, waiting for a human decision." action={<Button onClick={runScan} disabled={scan.isPending || settings.data?.approvedRootConfigured === false} testId="button-scan-repositories">{scan.isPending ? <LoaderCircle className="spin" size={15} /> : <RefreshCw size={15} />}{scan.isPending ? 'Scanning approved root' : settings.data?.approvedRootConfigured === false ? 'Root not configured' : 'Scan repositories'}</Button>} />
    {settings.data?.approvedRootConfigured === false && <div className="inline-alert alert-error" role="status"><ShieldCheck size={15} /> Repository scanning is unavailable until the approved root is configured server-side.</div>}
    {scan.isError && <div className="inline-alert alert-error" role="alert">Scan did not complete. Your repository metadata was not changed. <button onClick={runScan}>Retry scan</button></div>}
    {scanMessage && <div className="inline-alert alert-success" role="status"><CheckCircle2 size={15} /> Scan complete — {scanMessage}<button aria-label="Dismiss scan summary" onClick={() => setScanMessage('')}><X size={14} /></button></div>}
    {overview.isLoading ? <><div className="metric-grid">{[0,1,2,3].map((i) => <div className="metric-card skeleton-card" key={i}><i /><b /></div>)}</div><section className="panel"><SkeletonRows /></section></> :
      overview.isError || !data ? <QueryError retry={refresh} message="Overview data is unavailable. Check the API connection and retry." /> :
      <>
        <section className="metric-grid" aria-label="Factory totals">
          <Metric label="Repositories" value={data.repositoryCount} icon={<FolderGit2 size={17} />} detail="Under approved root" accent="teal" />
          <Metric label="All candidates" value={data.taskCount} icon={<GitCommitHorizontal size={17} />} detail="Commit-mined records" accent="gold" />
          <Metric label="Awaiting review" value={data.needsReviewCount} icon={<Clock3 size={17} />} detail="Human decision needed" accent="rust" />
          <Metric label="Accepted" value={data.acceptedCount} icon={<CheckCircle2 size={17} />} detail={`${data.rejectedCount} rejected`} accent="blue" />
        </section>
        <div className="overview-columns">
          <section className="panel activity-panel">
            <div className="panel-heading"><div><div className="eyebrow">LATEST INTAKE</div><h2>Recent candidates</h2></div><Link className="text-link" href="/tasks">Review queue <ArrowRight size={14} /></Link></div>
            {data.recentTasks.length === 0 ? <EmptyState icon={<GitCommitHorizontal size={20} />} title="No candidates in the queue" detail="Scan approved repositories to find substantive commit candidates." /> :
              <div className="candidate-list">{data.recentTasks.slice(0, 6).map((task) => <TaskRow key={task.id} task={task} compact />)}</div>}
            <div className="panel-foot"><span><Activity size={14} /> Last repository scan</span><strong>{formatDate(data.lastScanAt)}</strong></div>
          </section>
          <section className="panel repos-panel">
            <div className="panel-heading"><div><div className="eyebrow">SCOPE CONTROL</div><h2>Repositories</h2></div><span className="count-tag">{data.repositoryCount} tracked</span></div>
            {repositories.isLoading ? <SkeletonRows count={3} /> : repositories.isError ? <QueryError retry={() => void repositories.refetch()} message="Repository scope could not be read." /> :
              repositories.data?.length ? <div className="repo-list">{repositories.data.slice(0,5).map((repo) => <div className="repo-row" key={repo.id} data-testid={`repository-${repo.id}`}><span className="repo-symbol"><FolderGit2 size={16} /></span><div className="repo-info"><strong>{repo.name}</strong><small><code>{repo.relativePath}</code>{repo.branch && <span> · {repo.branch}</span>}</small></div><span className="repo-scan">{repo.lastScannedAt ? formatDate(repo.lastScannedAt) : 'Pending'}</span></div>)}</div> :
              <EmptyState icon={<FolderGit2 size={20} />} title="No repositories registered" detail="The approved root is configured by the server. No paths can be added here." />}
            <div className="scope-note"><ShieldCheck size={15} /><span>Source repositories are read-only. Scans only inspect approved paths.</span></div>
          </section>
        </div>
        <div className="assurance-strip"><div className="assurance-mark"><ShieldCheck size={18} /></div><div><strong>Inspection, not execution.</strong><span>Benchmark Factory reads repository history and changed-file metadata. Mined code and agents are never run.</span></div><span className="assurance-code">POLICY / SAFE-01</span></div>
      </>}
  </div>;
}
function Metric({ label, value, icon, detail, accent }: { label: string; value: number; icon: ReactNode; detail: string; accent: string }) {
  return <article className={`metric-card metric-${accent}`} data-testid={`metric-${label.toLowerCase().replaceAll(' ', '-')}`}><div className="metric-top"><span>{label}</span><span className="metric-icon">{icon}</span></div><div className="metric-value">{value.toLocaleString()}</div><div className="metric-detail">{detail}</div></article>;
}
function EmptyState({ icon, title, detail, children }: { icon: ReactNode; title: string; detail: string; children?: ReactNode }) {
  return <div className="empty-state"><div className="empty-icon">{icon}</div><strong>{title}</strong><p>{detail}</p>{children}</div>;
}
function TaskRow({ task, compact = false, selected, onSelect }: { task: FactoryTask; compact?: boolean; selected?: boolean; onSelect?: (id: string, checked: boolean) => void }) {
  return <article className={`task-row ${compact ? 'task-row-compact' : ''}`} data-testid={`candidate-${task.id}`}>
    {!compact && onSelect && <input className="task-checkbox" type="checkbox" aria-label={`Select ${task.title}`} checked={Boolean(selected)} onChange={(event) => onSelect(task.id, event.target.checked)} data-testid={`select-candidate-${task.id}`} />}
    <span className="task-glyph"><GitCommitHorizontal size={17} /></span>
    <div className="task-main"><div className="task-title-line"><strong>{task.title}</strong><StatusPill status={task.status} /></div><div className="task-meta"><span>{task.repositoryName}</span><span className="meta-separator">/</span><code>{shortCommit(task.fixCommit)}</code><span className="meta-separator">·</span><span>{formatDate(task.createdAt)}</span></div>
      {!compact && <div className="task-facts"><span><FileCode2 size={13} /> {task.codeFileCount} code files</span><span>{task.changedLines} lines changed</span><span className={task.testFilesChanged ? 'fact-positive' : ''}>{task.testFilesChanged ? <Check size={12} /> : <X size={12} />} Tests {task.testFilesChanged ? 'changed' : 'not changed'}</span></div>}
    </div>
    <div className="commit-pair"><span>BASE <code>{shortCommit(task.baseCommit)}</code></span><span>FIX <code>{shortCommit(task.fixCommit)}</code></span></div>
    {compact && <ArrowRight className="row-arrow" size={15} />}
  </article>;
}

function TasksPage() {
  const queryClient = useQueryClient();
  const [filter, setFilter] = useState<'all'|TaskStatus>('needs_review');
  const [selected, setSelected] = useState<string[]>([]);
  const [activeTask, setActiveTask] = useState<string | null>(null);
  const [reviewNote, setReviewNote] = useState('');
  const [search, setSearch] = useState('');
  const params = useMemo(() => filter === 'all' ? undefined : { status: filter }, [filter]);
  const tasks = useListFactoryTasks(params);
  const review = useReviewFactoryTask();
  const exportMutation = useExportFactoryCandidates();
  const taskList = (tasks.data ?? []).filter((task) => `${task.title} ${task.repositoryName} ${task.fixCommit}`.toLowerCase().includes(search.toLowerCase()));
  const invalidateTasks = () => {
    void queryClient.invalidateQueries({ queryKey: getListFactoryTasksQueryKey() });
    void queryClient.invalidateQueries({ queryKey: getGetFactoryOverviewQueryKey() });
  };
  const submitReview = (status: 'accepted'|'rejected') => {
    if (!activeTask) return;
    review.mutate({ taskId: activeTask, data: { status, ...(reviewNote.trim() ? { reviewNote: reviewNote.trim() } : {}) } }, {
      onSuccess: () => { setActiveTask(null); setReviewNote(''); invalidateTasks(); },
    });
  };
  const select = (id: string, checked: boolean) => setSelected((current) => checked ? (current.includes(id) || current.length >= 50 ? current : [...current, id]) : current.filter((item) => item !== id));
  const acceptedSelected = taskList.filter((task) => selected.includes(task.id) && task.status === 'accepted').map((task) => task.id);
  const exportAccepted = () => exportMutation.mutate({ data: { taskIds: acceptedSelected } }, { onSuccess: (blob) => {
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a'); anchor.href = url; anchor.download = 'benchmark-candidates.tar.gz'; anchor.click();
    URL.revokeObjectURL(url);
  } });
  return <div className="page-enter">
    <PageHeading eyebrow="CANDIDATE INTAKE / 02" title="Review candidates" description="Inspect commit metadata, then make an explicit accept or reject decision." action={<Button variant="secondary" disabled={acceptedSelected.length === 0 || exportMutation.isPending} onClick={exportAccepted} testId="button-export-candidates">{exportMutation.isPending ? <LoaderCircle className="spin" size={15} /> : <ArrowDownToLine size={15} />}Export accepted {acceptedSelected.length > 0 ? `(${acceptedSelected.length})` : ''}</Button>} />
    <div className="review-notice"><ShieldCheck size={16} /><span>Acceptance records your review decision only. It does not verify difficulty, execute code, or run an agent.</span></div>
    {exportMutation.isError && <div className="inline-alert alert-error" role="alert">Export could not be created. Try again after selecting accepted candidates.</div>}
    <section className="panel queue-panel">
      <div className="queue-toolbar"><div className="filter-tabs" role="tablist" aria-label="Candidate status">
        {[['needs_review','Needs review'],['accepted','Accepted'],['rejected','Rejected'],['all','All']].map(([value,label]) => <button key={value} role="tab" aria-selected={filter === value} className={`filter-tab ${filter === value ? 'selected' : ''}`} onClick={() => { setFilter(value as typeof filter); setSelected([]); }} data-testid={`filter-${value}`}>{label}</button>)}
      </div><label className="search-box"><Search size={15} /><input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Find candidate or repository" aria-label="Search candidates" data-testid="input-search-candidates" />{search && <button aria-label="Clear search" onClick={() => setSearch('')}><X size={13} /></button>}</label></div>
      <div className="queue-summary"><span>{tasks.data ? `${taskList.length} candidate${taskList.length === 1 ? '' : 's'}` : 'Candidate records'}</span><span>{filter === 'needs_review' ? 'Awaiting your decision' : 'Repository history metadata'}</span></div>
      {tasks.isLoading ? <SkeletonRows /> : tasks.isError ? <QueryError retry={() => void tasks.refetch()} message="Candidate records could not be loaded." /> :
        taskList.length ? <div className="task-list">{taskList.map((task) => <div className="task-card-wrap" key={task.id}><TaskRow task={task} selected={selected.includes(task.id)} onSelect={select} /><div className="task-actions">
          {task.status === 'needs_review' ? <Button variant="quiet" onClick={() => { setActiveTask(task.id); setReviewNote(''); }} testId={`button-review-${task.id}`}>Review decision <ArrowRight size={13} /></Button> :
            task.reviewNote && <span className="reviewed-note" title={task.reviewNote}>Note: {task.reviewNote}</span>}
          {task.status === 'accepted' && <span className="export-hint">Select to export metadata</span>}
        </div></div>)}</div> : <EmptyState icon={filter === 'needs_review' ? <CheckCircle2 size={20} /> : <Search size={20} />} title={search ? 'No matching candidates' : filter === 'needs_review' ? 'Queue is clear' : `No ${filter === 'all' ? '' : filter + ' '}candidates yet`} detail={search ? 'Try another title, repository, or commit hash.' : 'Candidates appear here after a scan of approved repositories.'} />}
    </section>
    <div className="page-footnote"><Database size={14} /><span>Candidate bundles contain accepted metadata records only and download as a gzip tar archive.</span></div>
    {activeTask && <div className="dialog-scrim" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !review.isPending) setActiveTask(null); }}><section className="review-dialog" role="dialog" aria-modal="true" aria-labelledby="review-title">
      <div className="dialog-top"><div><div className="eyebrow">OPERATOR DECISION</div><h2 id="review-title">Review candidate</h2></div><button className="icon-button" aria-label="Close review" onClick={() => setActiveTask(null)} disabled={review.isPending}><X size={18} /></button></div>
      <p className="dialog-copy">Choose a disposition for this mined commit. Your decision is recorded with an optional note.</p>
      <label className="field-label" htmlFor="review-note">Review note <span>Optional</span></label><textarea id="review-note" maxLength={4000} rows={4} value={reviewNote} onChange={(event) => setReviewNote(event.target.value)} placeholder="Record the reasoning behind this decision…" data-testid="input-review-note" />
      {review.isError && <p className="field-error" role="alert">Review could not be saved. Please retry.</p>}
      <div className="dialog-actions"><Button variant="secondary" onClick={() => setActiveTask(null)} disabled={review.isPending}>Cancel</Button><span className="dialog-spacer" /><Button variant="danger" onClick={() => submitReview('rejected')} disabled={review.isPending} testId="button-reject-task">{review.isPending ? <LoaderCircle className="spin" size={14} /> : <XCircle size={15} />}Reject</Button><Button onClick={() => submitReview('accepted')} disabled={review.isPending} testId="button-accept-task">{review.isPending ? <LoaderCircle className="spin" size={14} /> : <CheckCircle2 size={15} />}Accept</Button></div>
    </section></div>}
  </div>;
}

function MemoryPage() {
  const queryClient = useQueryClient();
  const diagnostics = useListFactoryDiagnostics();
  const patterns = useListFactoryPatterns();
  const tasks = useListFactoryTasks();
  const createDiagnostic = useCreateFactoryDiagnostic();
  const createPattern = useCreateFactoryPattern();
  const [tab, setTab] = useState<'diagnostics'|'patterns'>('diagnostics');
  const [taskId, setTaskId] = useState('');
  const [diagCategory, setDiagCategory] = useState<Category>('benchmark_quality');
  const [summary, setSummary] = useState('');
  const [patternCategory, setPatternCategory] = useState<Category>('scope');
  const [description, setDescription] = useState('');
  const [preventionRule, setPreventionRule] = useState('');
  const refreshDiagnostics = () => void queryClient.invalidateQueries({ queryKey: getListFactoryDiagnosticsQueryKey() });
  const submitDiagnostic = (event: FormEvent) => {
    event.preventDefault();
    if (!taskId || !summary.trim()) return;
    createDiagnostic.mutate({ data: { taskId, category: diagCategory, summary: summary.trim() } }, { onSuccess: () => { setSummary(''); refreshDiagnostics(); } });
  };
  const submitPattern = (event: FormEvent) => {
    event.preventDefault();
    if (!description.trim() || !preventionRule.trim()) return;
    createPattern.mutate({ data: { category: patternCategory, description: description.trim(), preventionRule: preventionRule.trim() } }, { onSuccess: () => {
      setDescription(''); setPreventionRule(''); void queryClient.invalidateQueries({ queryKey: getListFactoryPatternsQueryKey() });
    } });
  };
  return <div className="page-enter">
    <PageHeading eyebrow="MANUAL REVIEW RECORDS / 03" title="Review memory" description="Capture maintainer observations and reusable safeguards. Nothing is learned or applied automatically." />
    <div className="memory-intro"><div className="memory-seal"><BookOpen size={20} /></div><div><strong>Human-authored reference, never an agent memory.</strong><p>Diagnostics attach a note to a candidate. Patterns preserve guidance for future human reviews.</p></div><span className="assurance-code">MANUAL ONLY</span></div>
    <div className="memory-tabs" role="tablist" aria-label="Memory record type">
      <button role="tab" aria-selected={tab === 'diagnostics'} className={tab === 'diagnostics' ? 'active' : ''} onClick={() => setTab('diagnostics')}><Activity size={15} /> Diagnostics <span>{diagnostics.data?.length ?? '—'}</span></button>
      <button role="tab" aria-selected={tab === 'patterns'} className={tab === 'patterns' ? 'active' : ''} onClick={() => setTab('patterns')}><Sparkles size={15} /> Guidance patterns <span>{patterns.data?.length ?? '—'}</span></button>
    </div>
    {tab === 'diagnostics' ? <div className="memory-layout">
      <section className="panel memory-records"><div className="panel-heading"><div><div className="eyebrow">REVIEW LOG</div><h2>Diagnostics</h2></div><span className="count-tag">{diagnostics.data?.length ?? 0} entries</span></div>
        {diagnostics.isLoading ? <SkeletonRows /> : diagnostics.isError ? <QueryError retry={() => void diagnostics.refetch()} /> : diagnostics.data?.length ? <div className="memory-list">{diagnostics.data.map((item) => <article className="memory-entry" key={item.id} data-testid={`diagnostic-${item.id}`}><div className="entry-top"><CategoryTag category={item.category} /><time>{formatDate(item.createdAt)}</time></div><p>{item.summary}</p><div className="entry-reference"><GitCommitHorizontal size={13} /> Candidate <code>{shortCommit(item.taskId)}</code></div></article>)}</div> : <EmptyState icon={<Activity size={19} />} title="No diagnostics recorded" detail="Add the first manual observation using the form." />}
      </section>
      <form className="panel memory-form" onSubmit={submitDiagnostic}><div className="eyebrow">NEW ENTRY</div><h2>Log a diagnostic</h2><p className="form-intro">Record a specific observation for a candidate under review.</p>
        <label className="field-label" htmlFor="diagnostic-task">Candidate</label><select id="diagnostic-task" value={taskId} onChange={(event) => setTaskId(event.target.value)} required data-testid="select-diagnostic-task"><option value="">Choose a candidate…</option>{(tasks.data ?? []).map((task) => <option value={task.id} key={task.id}>{task.repositoryName} — {task.title}</option>)}</select>
        <label className="field-label" htmlFor="diagnostic-category">Category</label><select id="diagnostic-category" value={diagCategory} onChange={(event) => setDiagCategory(event.target.value as Category)} data-testid="select-diagnostic-category">{categories.map((category) => <option key={category} value={category}>{categoryLabel(category)}</option>)}</select>
        <label className="field-label" htmlFor="diagnostic-summary">Observation</label><textarea id="diagnostic-summary" value={summary} onChange={(event) => setSummary(event.target.value)} maxLength={4000} rows={5} placeholder="What should the maintainer know about this candidate?" required data-testid="input-diagnostic-summary" />
        {tasks.isError && <p className="field-error">Candidate options could not be loaded.</p>}{createDiagnostic.isError && <p className="field-error" role="alert">Diagnostic could not be saved. Please retry.</p>}
        <Button type="submit" disabled={createDiagnostic.isPending || !taskId || !summary.trim()} testId="button-save-diagnostic">{createDiagnostic.isPending ? <LoaderCircle className="spin" size={14} /> : <Plus size={15} />}Save diagnostic</Button>
      </form>
    </div> : <div className="memory-layout">
      <section className="panel memory-records"><div className="panel-heading"><div><div className="eyebrow">REUSABLE GUIDANCE</div><h2>Review patterns</h2></div><span className="count-tag">{patterns.data?.length ?? 0} entries</span></div>
        {patterns.isLoading ? <SkeletonRows /> : patterns.isError ? <QueryError retry={() => void patterns.refetch()} /> : patterns.data?.length ? <div className="memory-list">{patterns.data.map((item) => <article className="pattern-entry" key={item.id} data-testid={`pattern-${item.id}`}><div className="entry-top"><CategoryTag category={item.category} /><time>{formatDate(item.createdAt)}</time></div><h3>{item.description}</h3><div className="prevention-rule"><span>PREVENTION RULE</span><p>{item.preventionRule}</p></div><div className="entry-reference"><SlidersHorizontal size={13} /> Applied {item.timesApplied} times · entered manually</div></article>)}</div> : <EmptyState icon={<BookOpen size={19} />} title="No guidance patterns yet" detail="Add a maintainer-authored rule for future human reviews." />}
      </section>
      <form className="panel memory-form" onSubmit={submitPattern}><div className="eyebrow">NEW GUIDANCE</div><h2>Record a pattern</h2><p className="form-intro">Write a practical rule that helps reviewers spot a recurring concern.</p>
        <label className="field-label" htmlFor="pattern-category">Category</label><select id="pattern-category" value={patternCategory} onChange={(event) => setPatternCategory(event.target.value as Category)} data-testid="select-pattern-category">{categories.map((category) => <option key={category} value={category}>{categoryLabel(category)}</option>)}</select>
        <label className="field-label" htmlFor="pattern-description">Pattern</label><textarea id="pattern-description" value={description} onChange={(event) => setDescription(event.target.value)} maxLength={2000} rows={3} placeholder="Describe the recurring signal…" required data-testid="input-pattern-description" />
        <label className="field-label" htmlFor="pattern-rule">Prevention rule</label><textarea id="pattern-rule" value={preventionRule} onChange={(event) => setPreventionRule(event.target.value)} maxLength={4000} rows={4} placeholder="What should a reviewer check or do?" required data-testid="input-pattern-rule" />
        {createPattern.isError && <p className="field-error" role="alert">Pattern could not be saved. Please retry.</p>}
        <Button type="submit" disabled={createPattern.isPending || !description.trim() || !preventionRule.trim()} testId="button-save-pattern">{createPattern.isPending ? <LoaderCircle className="spin" size={14} /> : <Plus size={15} />}Save guidance</Button>
      </form>
    </div>}
  </div>;
}
function categoryLabel(category: string) { return category.replaceAll('_', ' ').replace(/\b\w/g, (letter) => letter.toUpperCase()); }
function CategoryTag({ category }: { category: string }) { return <span className={`category-tag category-${category}`}>{categoryLabel(category)}</span>; }

function SettingsPage() {
  const queryClient = useQueryClient();
  const settings = useGetFactorySettings();
  const overview = useGetFactoryOverview();
  const update = useUpdateFactorySettings();
  const [batchSize, setBatchSize] = useState<number | null>(null);
  const displayed = batchSize ?? settings.data?.targetBatchSize ?? 20;
  const save = (event: FormEvent) => {
    event.preventDefault();
    update.mutate({ data: { targetBatchSize: displayed } }, { onSuccess: (data) => {
      setBatchSize(null);
      queryClient.setQueryData(getGetFactorySettingsQueryKey(), data);
      void queryClient.invalidateQueries({ queryKey: getGetFactorySettingsQueryKey() });
    } });
  };
  return <div className="page-enter">
    <PageHeading eyebrow="OPERATOR CONFIGURATION / 04" title="Settings" description="Tune candidate intake and inspect the server-owned repository boundary." />
    {settings.isLoading ? <div className="settings-grid"><section className="panel"><SkeletonRows count={3} /></section><section className="panel"><SkeletonRows count={2} /></section></div> :
      settings.isError || !settings.data ? <QueryError retry={() => void settings.refetch()} message="Factory settings could not be read." /> :
      <div className="settings-grid">
        <form className="panel settings-card" onSubmit={save}><div className="settings-card-icon"><SlidersHorizontal size={18} /></div><div className="eyebrow">INTAKE CONTROL</div><h2>Target batch size</h2><p>Limit the number of new candidates saved by one scan. This does not change repository scope.</p>
          <div className="batch-control"><button type="button" aria-label="Decrease batch size" onClick={() => setBatchSize(Math.max(1, displayed - 1))} disabled={displayed <= 1}>−</button><label htmlFor="batch-size" className="sr-only">Target batch size</label><input id="batch-size" type="number" min={1} max={100} value={displayed} onChange={(event) => setBatchSize(Math.min(100, Math.max(1, Number(event.target.value))))} data-testid="input-batch-size" /><button type="button" aria-label="Increase batch size" onClick={() => setBatchSize(Math.min(100, displayed + 1))} disabled={displayed >= 100}>+</button><span>candidates</span></div>
          <div className="range-labels"><span>1 minimum</span><span>100 maximum</span></div>{update.isError && <p className="field-error" role="alert">Settings were not saved. Please retry.</p>}{update.isSuccess && <p className="save-success"><CheckCircle2 size={14} /> Batch size saved</p>}
          <Button type="submit" disabled={update.isPending || displayed === settings.data.targetBatchSize} testId="button-save-settings">{update.isPending ? <LoaderCircle className="spin" size={14} /> : <Check size={14} />}Save setting</Button>
        </form>
        <section className="panel settings-card scope-settings"><div className="settings-card-icon scope"><ShieldCheck size={18} /></div><div className="eyebrow">SERVER-OWNED BOUNDARY</div><h2>Approved root</h2><p>Repository paths are configured by the server. The console cannot add roots or write into source repositories.</p>
          <div className={`root-status ${settings.data.approvedRootConfigured ? 'configured' : 'unconfigured'}`}><span className="root-status-dot" /><div><strong>{settings.data.approvedRootConfigured ? 'Approved root configured' : 'Approved root not configured'}</strong><small>{settings.data.approvedRootConfigured ? 'Discovery is limited to this boundary and its direct child folders.' : 'Set BENCHMARK_REPO_ROOT in the server environment to an approved folder.'}</small></div></div>
          <div className="settings-facts"><div><span>Repositories in scope</span><strong>{settings.data.repositoryCount}</strong></div><div><span>Last scan</span><strong>{formatDate(settings.data.lastScanAt)}</strong></div><div><span>Latest activity</span><strong>{overview.data?.lastScanAt ? formatDate(overview.data.lastScanAt) : 'No scan recorded'}</strong></div></div>
          <div className="scope-warning"><ShieldCheck size={15} /><span>Read-only source inspection. Mined code is never executed.</span></div>
          <div className="scope-warning auth-warning"><ShieldCheck size={15} /><span>Authentication is not configured. Production API access is disabled until access control is added.</span></div>
        </section>
      </div>}
  </div>;
}

function NotFoundPage() {
  return <div className="page-enter"><div className="not-found"><div className="not-found-code">404 / OUT OF SCOPE</div><h1>This console path is not available.</h1><p>Return to the overview to continue reviewing the factory.</p><Link href="/" className="button button-primary"><ArrowRight size={15} /> Return to overview</Link></div></div>;
}
function Router() {
  return <AppShell><Switch><Route path="/" component={OverviewPage} /><Route path="/tasks" component={TasksPage} /><Route path="/memory" component={MemoryPage} /><Route path="/settings" component={SettingsPage} /><Route component={NotFoundPage} /></Switch></AppShell>;
}
function App() {
  return <QueryClientProvider client={queryClient}><Router /></QueryClientProvider>;
}
export default App;
