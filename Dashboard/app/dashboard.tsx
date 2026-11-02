'use client';

import {createContext, useCallback, useContext, useEffect, useMemo, useRef, useState} from 'react';
import {
  Activity, BarChart3, BookOpen, BrainCircuit, BriefcaseBusiness, CalendarDays,
  CheckCircle2, ChevronRight, CircleAlert, Database, FileClock,
  GraduationCap, GripVertical, HeartPulse, History, LayoutDashboard, Link2,
  LockKeyhole, Menu, MessageSquare, Moon, Plus, RefreshCw, Send, ServerCog,
  Settings2, ShieldCheck, Sparkles, Sun, X,
} from 'lucide-react';
import {
  CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts';
import type {
  Analysis, CoachData, Commitment, ConnectionsData, DashboardPreferences,
  DashboardView, HistoryData, InsightsData, PillarsData, PrivacyData, Report,
  SystemData, TodayData, TrendsData, ViewData, ViewDataMap,
} from '@/lib/core';

type Icon = typeof LayoutDashboard;
type NavItem = {id: DashboardView; label: string; icon: Icon; section: 'daily' | 'reflect' | 'control'};
type ViewState = {data: ViewData | null; loading: boolean; error: string; loadedAt: number | null};

const navigation: NavItem[] = [
  {id: 'today', label: 'Today', icon: LayoutDashboard, section: 'daily'},
  {id: 'pillars', label: 'Pillars', icon: BriefcaseBusiness, section: 'daily'},
  {id: 'trends', label: 'Trends', icon: BarChart3, section: 'reflect'},
  {id: 'calendar', label: 'Calendar', icon: CalendarDays, section: 'reflect'},
  {id: 'coach', label: 'Coach', icon: MessageSquare, section: 'reflect'},
  {id: 'insights', label: 'Insights', icon: BrainCircuit, section: 'reflect'},
  {id: 'history', label: 'History', icon: History, section: 'reflect'},
  {id: 'connections', label: 'Connections', icon: Link2, section: 'control'},
  {id: 'privacy', label: 'Privacy', icon: LockKeyhole, section: 'control'},
  {id: 'system', label: 'System', icon: ServerCog, section: 'control'},
];

const viewCopy: Record<DashboardView, {eyebrow: string; title: string; description: string}> = {
  finance: {eyebrow: 'PRIVATE FINANCIAL RECORDS', title: 'Finance.', description: 'Confirmed accounts, balanced transactions, and explicit approvals.'},
  today: {eyebrow: 'THE CURRENT TRUTH', title: 'Today, without the noise.', description: 'Known state, honest gaps, and the next useful action.'},
  pillars: {eyebrow: 'THE WHOLE LIFE', title: 'Five pillars. One direction.', description: 'Evidence by life domain over the last 30 operating days.'},
  trends: {eyebrow: 'MEASURED, NOT GUESSED', title: 'Trends and coverage.', description: 'Device and self-report data remain distinguishable.'},
  calendar: {eyebrow: 'COMMITMENTS, NOT WISHES', title: 'Calendar.', description: 'Scheduled time is authoritative; purpose and evidence live in Core.'},
  coach: {eyebrow: 'CONTEXT BEFORE JUDGMENT', title: 'Your evidence-led coach.', description: 'Reports, regimes, candidate explanations, and practical repairs.'},
  insights: {eyebrow: 'EVIDENCE BEFORE STORIES', title: 'Behavioral intelligence.', description: 'Associations earn confidence slowly and always keep counterevidence.'},
  history: {eyebrow: 'AN AUDITABLE MEMORY', title: 'History and provenance.', description: 'Immutable events, corrections, sources, and confidence.'},
  connections: {eyebrow: 'THE NERVOUS SYSTEM', title: 'Connections.', description: 'Every bridge reveals its freshness and failures.'},
  privacy: {eyebrow: 'CONTROL THE MEMORY', title: 'Privacy and retention.', description: 'Sensitive prose stays encrypted; only approved abstractions travel.'},
  system: {eyebrow: 'QUIETLY RELIABLE', title: 'System health.', description: 'Jobs, errors, and AI spending at a glance.'},
};

const widgets: Partial<Record<DashboardView, Array<{id: string; label: string; size: string}>>> = {
  today: [
    {id: 'today-pulse', label: 'Daily pulse', size: 'wide'},
    {id: 'today-commitments', label: 'Active commitments', size: 'wide'},
    {id: 'today-evidence', label: 'Evidence rules', size: 'standard'},
  ],
  trends: [{id: 'trend-chart', label: '30-day signal map', size: 'wide'}],
  coach: [
    {id: 'coach-report', label: 'Latest report', size: 'wide'},
    {id: 'coach-regimes', label: 'Active regimes', size: 'standard'},
    {id: 'coach-reflection', label: 'Sunday reflection', size: 'wide'},
    {id: 'coach-assistant', label: 'Ask Ahsan OS', size: 'standard'},
  ],
  insights: [{id: 'insight-models', label: 'Personal calibration', size: 'wide'}],
};

const chartColors = ['#5eeac0', '#8ea4ff', '#f5a65b', '#ef769f'];
const titleCase = (value: string) => value.replace(/[._-]+/g, ' ').replace(/\b\w/g, letter => letter.toUpperCase());
const formatWhen = (value?: string | null) => {
  if (!value) return 'Not recorded';
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString('en-GB', {day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit'});
};
const formatDate = (value?: string | null) => {
  if (!value) return 'Unscheduled';
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleDateString('en-GB', {weekday: 'short', day: 'numeric', month: 'short'});
};

const PreferenceContext = createContext<{
  view: DashboardView;
  preferences: DashboardPreferences;
}>({view: 'today', preferences: {version: 1, theme: 'dark', hiddenWidgets: [], widgetOrder: {}}});

function Status({value}: {value: string}) {
  const normalized = value.toLowerCase();
  const tone = ['connected', 'healthy', 'completed', 'confirmed', 'active', 'ready', 'calibrated'].some(item => normalized.includes(item))
    ? 'good' : ['failed', 'error', 'expired', 'refuted'].some(item => normalized.includes(item))
      ? 'bad' : ['pending', 'proposed', 'stale', 'tentative', 'missing', 'insufficient'].some(item => normalized.includes(item)) ? 'warn' : '';
  return <span className={`status ${tone}`}><span />{titleCase(value)}</span>;
}

function Card({title, eyebrow, aside, widgetId, className = '', children}: {title?: string; eyebrow?: string; aside?: React.ReactNode; widgetId?: string; className?: string; children: React.ReactNode}) {
  const {view, preferences} = useContext(PreferenceContext);
  if (widgetId && preferences.hiddenWidgets.includes(widgetId)) return null;
  const order = widgetId ? preferences.widgetOrder[view]?.indexOf(widgetId) ?? -1 : -1;
  return <section className={`card ${className}`} data-widget={widgetId} style={order >= 0 ? {order} : undefined}>
    {(title || eyebrow || aside) && <header className="card-head"><div>{eyebrow && <span className="micro">{eyebrow}</span>}{title && <h2>{title}</h2>}</div>{aside}</header>}
    <div className="card-body">{children}</div>
  </section>;
}

function EmptyState({icon: Icon = Database, title, text}: {icon?: Icon; title: string; text: string}) {
  return <div className="empty-state"><span><Icon size={21} /></span><strong>{title}</strong><p>{text}</p></div>;
}

function MetricTile({label, value, detail, tone = 'violet'}: {label: string; value: React.ReactNode; detail: string; tone?: string}) {
  return <div className={`metric-tile ${tone}`}><span className="micro">{label}</span><strong>{value}</strong><small>{detail}</small></div>;
}

function Commitments({items}: {items: Commitment[]}) {
  if (!items.length) return <EmptyState icon={CalendarDays} title="Nothing scheduled here" text="Timed commitments appear after Calendar connects or a direct command creates one." />;
  return <div className="rows">{items.map(item => <article className="row" key={item.id}>
    <span className="row-icon"><CalendarDays size={17} /></span>
    <div className="row-main"><strong>{item.title}</strong><p>{formatWhen(item.scheduled_start ?? item.start)}{item.pillar ? ` · ${titleCase(item.pillar)}` : ''}</p></div>
    <Status value={item.status} />
  </article>)}</div>;
}

function PulseForm({data, onSaved}: {data: TodayData; onSaved: () => void}) {
  const [values, setValues] = useState({mood: data.daily_pulse?.mood ?? 5, energy: data.daily_pulse?.energy ?? 5, stress: data.daily_pulse?.stress ?? 5});
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');
  const save = async () => {
    setSaving(true); setMessage('');
    try {
      const response = await fetch('/api/pulse', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({
        source_event_id: `dashboard:${data.operational_date}:${Date.now()}`,
        occurred_at: new Date().toISOString(), source_timezone: data.timezone, ...values,
        timing: 'prework',
      })});
      const body = await response.json() as {error?: string};
      if (!response.ok) throw new Error(body.error ?? 'Pulse could not be saved.');
      setMessage('Pulse saved.'); onSaved();
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Pulse could not be saved.'); }
    finally { setSaving(false); }
  };
  return <Card title="20-second daily pulse" eyebrow="DIRECT SELF-REPORT" widgetId="today-pulse" aside={data.daily_pulse ? <Status value={data.daily_pulse.timing} /> : <Status value="missing" />}>
    <div className="pulse-grid">{(['mood', 'energy', 'stress'] as const).map(key => <label key={key}><span>{titleCase(key)} <strong>{values[key]}</strong></span><input type="range" min="0" max="10" value={values[key]} onChange={event => setValues(current => ({...current, [key]: Number(event.target.value)}))} /></label>)}</div>
    <div className="inline-actions"><button className="primary" onClick={() => void save()} disabled={saving}>{saving ? 'Saving…' : 'Save pulse'}</button>{message && <small>{message}</small>}</div>
  </Card>;
}

function TodayView({data, refresh}: {data: TodayData; refresh: () => void}) {
  const metric = (...names: string[]) => data.metrics.find(item => names.includes(item.name.toLowerCase()));
  const sleep = metric('sleep_duration', 'sleep_hours', 'sleep');
  const steps = metric('steps', 'step_count');
  const next = [...data.commitments].filter(item => item.scheduled_start).sort((a, b) => String(a.scheduled_start).localeCompare(String(b.scheduled_start)))[0];
  const display = (item: ReturnType<typeof metric>, suffix = '') => item?.value == null ? 'Unknown' : `${item.value}${item.unit ? ` ${item.unit}` : suffix}`;
  return <div className="view-stack">
    <section className="hero-card"><div><span className="micro">OPERATING DAY · {data.operational_date}</span><h2>Reality first. Story second.</h2><p>Missing data remains unknown. Every claim keeps its provenance.</p></div><div className="hero-orbit"><span>{data.metrics.length}</span><small>signals today</small></div></section>
    <div className="metric-grid">
      <MetricTile label="Sleep" value={display(sleep, ' h')} detail={sleep ? `${titleCase(sleep.source)} · ${Math.round(sleep.confidence * 100)}% confidence` : 'Awaiting Health or self-report'} tone="mint" />
      <MetricTile label="Steps" value={display(steps)} detail={steps ? `${titleCase(steps.source)} measurement` : 'No device aggregate yet'} tone="blue" />
      <MetricTile label="Context load" value={data.context_load.score == null ? 'Unknown' : `${data.context_load.score}/100`} detail={`${Math.round(data.context_load.coverage * 100)}% input coverage`} tone="amber" />
      <MetricTile label="Next block" value={next ? formatDate(next.scheduled_start) : 'Open'} detail={next ? next.title : 'No confirmed time block'} />
    </div>
    <PulseForm data={data} onSaved={refresh} />
    <div className="content-grid wide-left">
      <Card title="Active commitments" eyebrow="WHAT IS ACTUALLY COMMITTED" widgetId="today-commitments"><Commitments items={data.commitments} /></Card>
      <Card title="Evidence rules" eyebrow="WHAT THIS SYSTEM WILL NOT FAKE" widgetId="today-evidence"><ul className="principles">
        <li><CheckCircle2 size={16} /> Mood comes from you, not your wearable.</li>
        <li><CheckCircle2 size={16} /> Planned work earns no completion credit.</li>
        <li><CheckCircle2 size={16} /> Missing information never becomes zero.</li>
        <li><CheckCircle2 size={16} /> Sleep competes with commercial, schedule, and environmental explanations.</li>
      </ul></Card>
    </div>
  </div>;
}

const pillarMeta = [
  {key: 'business', label: 'Business', icon: BriefcaseBusiness, aim: 'Pipeline, meetings, closes, and revenue.'},
  {key: 'work', label: 'Work', icon: Activity, aim: 'Conversations, discovery, objections, and outcomes.'},
  {key: 'health', label: 'Health & Body', icon: HeartPulse, aim: 'Sleep, recovery, movement, nutrition, and body.'},
  {key: 'learning', label: 'Learning', icon: BookOpen, aim: 'Articulation, sales, communication, and research.'},
  {key: 'ca', label: 'CA Studies', icon: GraduationCap, aim: 'Lecture parts, focused minutes, questions, and revision.'},
];

function PillarsView({data}: {data: PillarsData}) {
  const countFor = (key: string) => Object.entries(data.event_counts).reduce((sum, [name, count]) => sum + (name.toLowerCase().includes(key) ? count : 0), 0);
  return <div className="view-stack"><div className="coverage-strip"><div><span className="micro">DATA COVERAGE</span><strong>{data.coverage_days} / {data.window_days} days</strong></div><div className="coverage-track"><span style={{width: `${Math.min(100, data.coverage_days / data.window_days * 100)}%`}} /></div><p>Coverage says where conclusions are possible—not whether the month was good or bad.</p></div>
    <div className="pillar-grid">{pillarMeta.map(({key, label, icon: Icon, aim}) => <Card key={key} className="pillar-card"><div className={`pillar-symbol ${key}`}><Icon size={22} /></div><span className="micro">{label}</span><strong>{countFor(key)} evidence events</strong><p>{aim}</p><div className="pillar-foot"><span>30-day window</span><ChevronRight size={15} /></div></Card>)}</div>
    <Card title="Event composition" eyebrow="SYSTEM TRANSPARENCY"><div className="compact-list">{Object.entries(data.event_counts).length ? Object.entries(data.event_counts).sort((a, b) => b[1] - a[1]).map(([name, count]) => <div key={name}><span>{titleCase(name)}</span><strong>{count}</strong></div>) : <EmptyState title="No events in this window" text="Once an integration contributes evidence, source counts appear here." />}</div></Card>
  </div>;
}

function TrendsView({data}: {data: TrendsData}) {
  const numeric = data.series.filter(point => typeof point.value === 'number');
  const names = [...new Set(numeric.map(point => point.name))].slice(0, 4);
  const rows = [...new Set(numeric.map(point => point.date))].sort().map(date => {
    const row: Record<string, string | number> = {date: date.slice(5)};
    for (const point of numeric.filter(item => item.date === date && names.includes(item.name))) row[point.name] = point.value as number;
    return row;
  });
  return <div className="view-stack"><div className="metric-grid compact"><MetricTile label="Coverage" value={`${data.coverage_days} days`} detail="Last 30 operating days" tone="mint" /><MetricTile label="Numeric signals" value={numeric.length} detail="Measurements charted" tone="blue" /><MetricTile label="Metric types" value={new Set(data.series.map(item => item.name)).size} detail="Distinct tracked measures" tone="amber" /><MetricTile label="Sources" value={new Set(data.series.map(item => item.source)).size} detail="Provenance retained" /></div>
    <Card title="30-day signal map" eyebrow="CORRELATION IS NOT CAUSATION" widgetId="trend-chart" aside={<span className="chart-legend">{names.map((name, index) => <span key={name}><i style={{background: chartColors[index]}} />{titleCase(name)}</span>)}</span>}>
      {rows.length ? <div className="chart-wrap"><ResponsiveContainer width="100%" height="100%"><LineChart data={rows} margin={{top: 12, right: 8, left: -24, bottom: 0}}><CartesianGrid stroke="var(--chart-grid)" vertical={false} /><XAxis dataKey="date" stroke="var(--muted)" tickLine={false} axisLine={false} fontSize={11} /><YAxis stroke="var(--muted)" tickLine={false} axisLine={false} fontSize={11} /><Tooltip contentStyle={{background: 'var(--surface)', border: '1px solid var(--line-bright)', borderRadius: 10}} />{names.map((name, index) => <Line key={name} dataKey={name} type="monotone" stroke={chartColors[index]} strokeWidth={2} dot={false} connectNulls={false} />)}</LineChart></ResponsiveContainer></div> : <EmptyState icon={BarChart3} title="No numeric trend yet" text="The chart waits for real measurements; an empty day will not become zero." />}
    </Card><p className="footnote"><CircleAlert size={15} /> Percent contributions remain locked until 56 eligible days and every calibration gate passes.</p>
  </div>;
}

function CalendarView({items}: {items: Commitment[]}) {
  const grouped = items.reduce<Record<string, Commitment[]>>((groups, item) => { const key = formatDate(item.start); (groups[key] ||= []).push(item); return groups; }, {});
  return <Card title="Scheduled commitments" eyebrow="GOOGLE CALENDAR IS THE TIME AUTHORITY" aside={<span className="count-pill">{items.length} items</span>}>{items.length ? <div className="calendar-list">{Object.entries(grouped).map(([date, commitments]) => <section key={date}><div className="calendar-date"><CalendarDays size={16} />{date}</div>{commitments.map(item => <article className="calendar-item" key={item.id}><span className="calendar-line" /><div><strong>{item.title}</strong><p>{formatWhen(item.start)}{item.end ? ` → ${formatWhen(item.end)}` : ''}</p></div><Status value={item.status} /></article>)}</section>)}</div> : <EmptyState icon={CalendarDays} title="No calendar commitments yet" text="Timed commands create events directly. Untimed tasks remain proposals until approved." />}</Card>;
}

function AnalysisCard({analysis}: {analysis: Analysis}) {
  const stage = analysis.eligible_days < 7 ? 'Observation only' : analysis.eligible_days < 21 ? 'Possible signal' : analysis.eligible_days < 56 ? 'Repeated association' : analysis.status;
  return <article className="analysis-card"><div><span className="micro">{titleCase(analysis.outcome_key)}</span><h3>{titleCase(stage)}</h3></div><Status value={analysis.status} /><div className="calibration-track"><span style={{width: `${Math.min(100, analysis.eligible_days / 56 * 100)}%`}} /></div><p>{analysis.eligible_days} eligible days · {Math.round(analysis.coverage * 100)}% coverage · model {analysis.model_version}</p>{analysis.attributions.map(item => <div className="factor-row" key={item.id}><span>{titleCase(item.factor_key)}</span><strong>{item.contribution_low == null ? 'Locked' : `${item.contribution_low.toFixed(0)}–${item.contribution_high?.toFixed(0)}%`}</strong></div>)}</article>;
}

function ReportCard({report}: {report: Report}) {
  const summary = report.latest_revision?.content.summary;
  return <div className="report-card"><div className="report-title"><div><span className="micro">{report.period_start} → {report.period_end}</span><h3>Weekly evidence report</h3></div><Status value={report.state} /></div><div className="report-kpis"><div><span>Events</span><strong>{String(summary?.event_count ?? '—')}</strong></div><div><span>XP</span><strong>{String(summary?.xp_total ?? '—')}</strong></div><div><span>Pulse coverage</span><strong>{report.latest_revision ? `${Math.round(report.latest_revision.content.coverage.daily_pulse * 100)}%` : '—'}</strong></div><div><span>Revision</span><strong>v{report.latest_revision?.revision_number ?? 0}</strong></div></div>{report.local_context_status !== 'complete' && <p className="report-warning"><CircleAlert size={15} /> Local Obsidian context was unavailable. This report still uses the canonical quantitative record.</p>}{report.latest_revision && <p className="report-note">{report.latest_revision.change_summary}</p>}</div>;
}

function CoachAssistant({view}: {view: DashboardView}) {
  const [message, setMessage] = useState(''); const [reply, setReply] = useState(''); const [busy, setBusy] = useState(false);
  const ask = async () => { if (!message.trim()) return; setBusy(true); setReply(''); try { const response = await fetch('/api/assistant', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({message, current_view: view})}); const body = await response.json() as {reply?: string; error?: string}; if (!response.ok) throw new Error(body.error ?? 'Coach is unavailable.'); setReply(body.reply ?? 'No evidence-backed answer is available.'); } catch (error) { setReply(error instanceof Error ? error.message : 'Coach is unavailable.'); } finally { setBusy(false); } };
  return <Card title="Ask Ahsan OS" eyebrow="READ-ONLY EVIDENCE TOOLS" widgetId="coach-assistant"><div className="assistant-box"><textarea value={message} onChange={event => setMessage(event.target.value)} placeholder="Did sleep, stress, or lead quality relate to my output?" rows={3} /><button className="primary" onClick={() => void ask()} disabled={busy || !message.trim()}>{busy ? <RefreshCw className="spin" size={15} /> : <Send size={15} />} Ask</button></div>{reply && <div className="assistant-reply"><Sparkles size={16} /><p>{reply}</p></div>}<small className="assistant-note">The coach can read approved cross-pillar evidence. It cannot access local prose, arbitrary SQL, or perform mutations.</small></Card>;
}

const reflectionQuestions = [
  {id: 'unexpected_context', text: 'What happened this week that the numbers cannot see?'},
  {id: 'commercial_conditions', text: 'Did lead quality, availability, objections, tools, or market conditions change?'},
  {id: 'capacity_context', text: 'Did illness, grief, conflict, travel, or schedule disruption affect your capacity?'},
  {id: 'helpful_conditions', text: 'What condition helped you perform or recover better?'},
  {id: 'next_repair', text: 'What is one realistic repair or if–then plan for the next cycle?'},
];

function ReflectionPanel({report}: {report: Report}) {
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false); const [message, setMessage] = useState('');
  const submit = async () => {
    const completed = reflectionQuestions.filter(item => answers[item.id]?.trim()).map(item => ({question_id: item.id, answer: answers[item.id].trim()}));
    if (!completed.length) { setMessage('Answer at least one question.'); return; }
    setSaving(true); setMessage('');
    try {
      const response = await fetch(`/api/reports/${report.report_id}/reflection`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({
        source_event_id: `dashboard-reflection:${report.report_id}:${Date.now()}`,
        occurred_at: new Date().toISOString(),
        source_timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Karachi',
        answers: completed,
        abstract_context: [],
      })});
      const body = await response.json() as {error?: string};
      if (!response.ok) throw new Error(body.error ?? 'Reflection could not be saved.');
      setAnswers({}); setMessage('Reflection encrypted for Windows. It belongs to the new cycle.');
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Reflection could not be saved.'); }
    finally { setSaving(false); }
  };
  return <Card title="Optional Sunday reflection" eyebrow="5–10 MINUTES · NEW CYCLE" widgetId="coach-reflection"><div className="reflection-list">{reflectionQuestions.map(item => <label key={item.id}><span>{item.text}</span><textarea rows={2} value={answers[item.id] ?? ''} onChange={event => setAnswers(current => ({...current, [item.id]: event.target.value}))} /></label>)}</div><div className="inline-actions"><button className="primary" disabled={saving} onClick={() => void submit()}>{saving ? 'Encrypting…' : 'Save reflection'}</button>{message && <small>{message}</small>}</div><p className="privacy-note"><LockKeyhole size={14} /> Full answers are encrypted for the Windows worker. Core retains only answer metadata and allowlisted abstract labels.</p></Card>;
}

function CoachView({data, refresh}: {data: CoachData; refresh: () => void}) {
  const latest = data.reports[0];
  const decide = async (id: string, action: 'confirm' | 'reject') => { await fetch(`/api/regimes/${id}/${action}`, {method: 'POST'}); refresh(); };
  return <div className="view-stack"><div className="metric-grid compact"><MetricTile label="Context load" value={data.context_load.score == null ? 'Unknown' : `${data.context_load.score}/100`} detail={`${Math.round(data.context_load.coverage * 100)}% observed`} tone="amber" /><MetricTile label="Reports" value={data.reports.length} detail="Immutable weekly snapshots" tone="mint" /><MetricTile label="Active regimes" value={data.regimes.filter(item => item.status === 'confirmed').length} detail="Baseline-aware contexts" tone="blue" /><MetricTile label="Calibrated models" value={data.analyses.filter(item => item.status === 'calibrated').length} detail="Percentages remain gated" /></div>
    <div className="content-grid wide-left"><Card title="Latest weekly report" eyebrow="SATURDAY–FRIDAY · SUNDAY DELIVERY" widgetId="coach-report">{latest ? <ReportCard report={latest} /> : <EmptyState icon={FileClock} title="No closed report yet" text="Core will publish the next quantitative report on Sunday even if Windows is offline." />}</Card><Card title="Regimes" eyebrow="PROPOSE, EXPLAIN, CONFIRM" widgetId="coach-regimes">{data.regimes.length ? <div className="regime-list">{data.regimes.map(item => <article key={item.id}><div><strong>{titleCase(item.type)}</strong><p>{item.explanation}</p><small>{item.start_date}{item.end_date ? ` → ${item.end_date}` : ''}</small></div><Status value={item.status} />{item.status === 'proposed' && <div className="tiny-actions"><button onClick={() => void decide(item.id, 'confirm')}>Confirm</button><button onClick={() => void decide(item.id, 'reject')}>Reject</button></div>}</article>)}</div> : <EmptyState title="No regimes proposed" text="Ramadan, travel, exams, illness, and work sprints never change comparisons silently." />}</Card></div>
    <Card title="Personal calibration" eyebrow="PERCENTAGES UNLOCK ONLY AFTER VALIDATION" widgetId="insight-models"><div className="analysis-grid">{data.analyses.length ? data.analyses.map(item => <AnalysisCard key={item.analysis_id} analysis={item} />) : <EmptyState icon={BrainCircuit} title="Calibration has not started" text="The analyzer needs a tracked outcome plus daily sleep, energy, and stress observations." />}</div></Card>
    {latest && <ReflectionPanel report={latest} />}
    <CoachAssistant view="coach" />
  </div>;
}

function InsightsView({data}: {data: InsightsData}) {
  return <div className="view-stack"><div className="insight-grid">{data.insights.length ? data.insights.map(item => <Card key={item.id} className="insight-card" aside={<Status value={item.status} />}><div className="confidence"><span style={{width: `${item.confidence * 100}%`}} /></div><h3>{item.hypothesis}</h3><div className="insight-stats"><span><strong>{item.matched_days}</strong> matched days</span><span><strong>{Math.round(item.confidence * 100)}%</strong> confidence</span><span><strong>{Math.round(item.missing_data_coverage * 100)}%</strong> missing</span></div><div className="evidence-pair"><div><span className="micro">SUPPORT</span><strong>{item.supporting_event_ids.length} events</strong></div><div><span className="micro">COUNTEREVIDENCE</span><strong>{item.counterevidence_event_ids.length} events</strong></div></div></Card>) : <Card><EmptyState icon={BrainCircuit} title="No promoted behavioral claims" text="That is healthy. The system waits for matched days and counterevidence." /></Card>}</div>{data.analyses?.length ? <Card title="Model validation" eyebrow="ASSOCIATION, NOT DIAGNOSIS" widgetId="insight-models"><div className="analysis-grid">{data.analyses.map(item => <AnalysisCard key={item.analysis_id} analysis={item} />)}</div></Card> : null}</div>;
}

function HistoryView({data}: {data: HistoryData}) {
  const summary = (payload: Record<string, unknown>) => { const value = payload.safe_summary ?? payload.summary ?? payload.metric_name; return typeof value === 'string' && value.trim() ? value : 'Structured event recorded'; };
  return <Card title="Canonical event ledger" eyebrow="ORIGINAL EVIDENCE IS NEVER OVERWRITTEN" aside={<span className="count-pill">latest {data.events.length}</span>}>{data.events.length ? <div className="timeline">{data.events.map(event => <article key={event.event_id}><span className="timeline-node" /><div className="timeline-copy"><div><strong>{summary(event.payload)}</strong><Status value={event.privacy_class} /></div><p>{titleCase(event.event_type)} · {titleCase(event.source)} · {event.operational_date}</p><small>ID {event.event_id.slice(0, 8)} · {Math.round(event.confidence * 100)}% confidence{event.supersedes_event_id ? ' · correction' : ''}</small></div></article>)}</div> : <EmptyState icon={FileClock} title="The ledger is empty" text="Accepted messages, health aggregates, and corrections will appear here." />}</Card>;
}

function ConnectionsView({data}: {data: ConnectionsData}) {
  const expected = ['telegram', 'obsidian', 'google_sheets', 'google_calendar', 'apple_health']; const byName = new Map(data.connections.map(item => [item.integration.toLowerCase(), item]));
  const connections = expected.map(name => byName.get(name) ?? {integration: name, status: 'not_connected', last_attempt_at: null, last_success_at: null, failure_category: null, manual_intervention_required: true, details: {}});
  return <div className="view-stack"><Card title="Integration health" eyebrow="STALE DATA SHOULD LOOK STALE"><div className="connection-list">{connections.map(item => <article key={item.integration}><span className="connection-symbol"><Link2 size={18} /></span><div><strong>{titleCase(item.integration)}</strong><p>Last success: {formatWhen(item.last_success_at)}{item.failure_category ? ` · ${titleCase(item.failure_category)}` : ''}</p></div>{item.manual_intervention_required && <span className="manual"><CircleAlert size={14} /> attention</span>}<Status value={item.status} /></article>)}</div></Card><p className="footnote"><ShieldCheck size={15} /> Core credentials remain on authenticated server routes and never enter browser JavaScript.</p></div>;
}

function PrivacyView({data}: {data: PrivacyData}) { return <div className="view-stack"><div className="metric-grid compact"><MetricTile label="Pending envelopes" value={data.pending_envelopes} detail="Waiting for Windows" tone="mint" /><MetricTile label="Next expiration" value={data.next_expiration ? formatDate(data.next_expiration) : 'None'} detail={data.next_expiration ? formatWhen(data.next_expiration) : 'No undelivered payload'} tone="amber" /><MetricTile label="Default retention" value={`${data.default_retention_days} days`} detail="Deleted after delivery" tone="blue" /><MetricTile label="Vacation maximum" value={`${data.maximum_vacation_days} days`} detail="Manual extension only" /></div><div className="content-grid"><Card title="Sensitive path" eyebrow="CLOUD CANNOT DECRYPT"><ol className="flow-list"><li><span>1</span>Plaintext exists only in application memory.</li><li><span>2</span>The complete payload is sealed for Windows.</li><li><span>3</span>Cloud stores ciphertext and approved abstract labels.</li><li><span>4</span>Windows decrypts locally, writes Obsidian, and acknowledges deletion.</li></ol></Card><Card title="Analysis boundary" eyebrow="STRUCTURE WITHOUT LEAKAGE"><ul className="principles"><li><LockKeyhole size={16} /> Reports use allowlisted numbers and categories.</li><li><LockKeyhole size={16} /> Raw journal quotations never enter cloud reports.</li><li><LockKeyhole size={16} /> Clipped and generated notes are excluded by default.</li><li><LockKeyhole size={16} /> Uncertain categories become context unspecified.</li></ul></Card></div></div>; }

function SystemView({data}: {data: SystemData}) { const used = Math.min(100, data.openai_hard_ceiling_usd ? data.openai_estimated_month_usd / data.openai_hard_ceiling_usd * 100 : 0); return <div className="view-stack"><div className="metric-grid compact"><MetricTile label="Pending jobs" value={data.pending_jobs} detail="Projection queue" tone="mint" /><MetricTile label="Jobs with errors" value={data.jobs_with_errors} detail="Safe retries remain enabled" tone={data.jobs_with_errors ? 'rose' : 'blue'} /><MetricTile label="AI usage" value={`$${data.openai_estimated_month_usd.toFixed(2)}`} detail={`Alert at $${data.openai_alert_usd.toFixed(2)}`} tone="amber" /><MetricTile label="Hard ceiling" value={`$${data.openai_hard_ceiling_usd.toFixed(2)}`} detail="Essential logging is protected" /></div><Card title="OpenAI spending guardrail" eyebrow="KEEP THE OS CHEAP"><div className="budget"><div><span style={{width: `${used}%`}} /></div><p>Retrospective analysis is reduced first. Direct logging and commands remain available.</p></div></Card><Card title="Resilience contract" eyebrow="CORE FIRST, PROJECTIONS SECOND"><div className="resilience-grid"><div><Database /><strong>Canonical event committed</strong><p>The source of truth survives projection failures.</p></div><div><RefreshCw /><strong>Projections retry</strong><p>External tools recover independently.</p></div><div><ShieldCheck /><strong>No false zeros</strong><p>Unavailable sources create unknown data.</p></div></div></Card></div>; }

function validateViewData(view: DashboardView, value: unknown): ViewData {
  if (!value || typeof value !== 'object') throw new Error('Core returned an invalid response.');
  const data = value as Record<string, unknown>;
  const required: Record<DashboardView, string> = {finance: 'timezone', today: 'metrics', pillars: 'event_counts', trends: 'series', calendar: 'commitments', coach: 'reports', insights: 'insights', history: 'events', connections: 'connections', privacy: 'pending_envelopes', system: 'pending_jobs'};
  if (!(required[view] in data)) throw new Error(`Core response did not match the ${view} view.`);
  return value as ViewData;
}

function renderView(view: DashboardView, data: ViewData, refresh: () => void) {
  if (view === 'today') return <TodayView data={data as TodayData} refresh={refresh} />;
  if (view === 'pillars') return <PillarsView data={data as PillarsData} />;
  if (view === 'trends') return <TrendsView data={data as TrendsData} />;
  if (view === 'calendar') return <CalendarView items={(data as ViewDataMap['calendar']).commitments} />;
  if (view === 'coach') return <CoachView data={data as CoachData} refresh={refresh} />;
  if (view === 'insights') return <InsightsView data={data as InsightsData} />;
  if (view === 'history') return <HistoryView data={data as HistoryData} />;
  if (view === 'connections') return <ConnectionsView data={data as ConnectionsData} />;
  if (view === 'privacy') return <PrivacyView data={data as PrivacyData} />;
  return <SystemView data={data as SystemData} />;
}

function WidgetDrawer({view, preferences, update, close}: {view: DashboardView; preferences: DashboardPreferences; update: (next: DashboardPreferences) => void; close: () => void}) {
  const available = widgets[view] ?? [];
  const order = preferences.widgetOrder[view] ?? available.map(item => item.id);
  const move = (id: string, delta: number) => { const next = [...order]; const index = next.indexOf(id); const target = Math.max(0, Math.min(next.length - 1, index + delta)); if (index < 0 || index === target) return; [next[index], next[target]] = [next[target], next[index]]; update({...preferences, widgetOrder: {...preferences.widgetOrder, [view]: next}}); };
  const toggle = (id: string) => update({...preferences, hiddenWidgets: preferences.hiddenWidgets.includes(id) ? preferences.hiddenWidgets.filter(item => item !== id) : [...preferences.hiddenWidgets, id]});
  return <div className="drawer-panel"><header><div><span className="micro">CURATED LAYOUT</span><h2>Widgets for {titleCase(view)}</h2></div><button onClick={close} aria-label="Close widgets"><X /></button></header><p>Hide or reorder approved modules. Their size stays fixed so the page never jumps while data loads.</p><div className="widget-list">{available.length ? order.map(id => { const item = available.find(widget => widget.id === id); if (!item) return null; const hidden = preferences.hiddenWidgets.includes(id); return <article key={id}><GripVertical size={16} /><div><strong>{item.label}</strong><small>{item.size}</small></div><button onClick={() => move(id, -1)} aria-label="Move up">↑</button><button onClick={() => move(id, 1)} aria-label="Move down">↓</button><button className={hidden ? 'off' : ''} onClick={() => toggle(id)}>{hidden ? 'Show' : 'Hide'}</button></article>; }) : <EmptyState title="No configurable widgets" text="This view uses a fixed operational layout." />}</div></div>;
}

export default function Dashboard({signedIn, signInUrl, initialPreferences, displayName}: {signedIn: boolean; signInUrl: string; initialPreferences: DashboardPreferences; displayName: string}) {
  const [view, setView] = useState<DashboardView>('today');
  const [states, setStates] = useState<Partial<Record<DashboardView, ViewState>>>({});
  const [menuOpen, setMenuOpen] = useState(false); const [drawerOpen, setDrawerOpen] = useState(false);
  const [preferences, setPreferences] = useState(initialPreferences);
  const controllers = useRef(new Map<DashboardView, AbortController>());
  const requestVersions = useRef(new Map<DashboardView, number>());
  const statesRef = useRef(states);
  const current = states[view] ?? {data: null, loading: signedIn, error: '', loadedAt: null};
  const copy = viewCopy[view];

  const persistPreferences = useCallback((next: DashboardPreferences) => {
    setPreferences(next); document.documentElement.dataset.theme = next.theme;
    void fetch('/api/preferences', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(next)});
  }, []);

  useEffect(() => { document.documentElement.dataset.theme = preferences.theme; }, [preferences.theme]);
  useEffect(() => { statesRef.current = states; }, [states]);

  const load = useCallback(async (target: DashboardView, force = false) => {
    if (!signedIn) return;
    const existing = statesRef.current[target];
    if (!force && existing?.data && existing.loadedAt && Date.now() - existing.loadedAt < 30_000) return;
    controllers.current.get(target)?.abort();
    const controller = new AbortController(); controllers.current.set(target, controller);
    const version = (requestVersions.current.get(target) ?? 0) + 1; requestVersions.current.set(target, version);
    setStates(all => ({...all, [target]: {...(all[target] ?? {data: null, error: '', loadedAt: null}), loading: true, error: ''}}));
    try {
      const response = await fetch(`/api/core/${target}`, {cache: 'no-store', signal: controller.signal});
      const body = await response.json() as unknown;
      if (!response.ok) throw new Error((body as {error?: string}).error ?? 'Unable to load this view.');
      const validated = validateViewData(target, body);
      if (requestVersions.current.get(target) !== version) return;
      setStates(all => ({...all, [target]: {data: validated, loading: false, error: '', loadedAt: Date.now()}}));
    } catch (reason) {
      if (controller.signal.aborted || requestVersions.current.get(target) !== version) return;
      setStates(all => ({...all, [target]: {data: all[target]?.data ?? null, loading: false, error: reason instanceof Error ? reason.message : 'Unable to load this view.', loadedAt: all[target]?.loadedAt ?? null}}));
    }
  }, [signedIn]);

  useEffect(() => {
    const target = view;
    const controllerMap = controllers.current;
    void load(target);
    return () => controllerMap.get(target)?.abort();
  }, [view, load]);

  const grouped = useMemo(() => ({daily: navigation.filter(item => item.section === 'daily'), reflect: navigation.filter(item => item.section === 'reflect'), control: navigation.filter(item => item.section === 'control')}), []);
  const choose = (id: DashboardView) => { setView(id); setMenuOpen(false); };
  const navGroup = (label: string, items: NavItem[]) => <div className="nav-group"><span className="nav-heading">{label}</span>{items.map(({id, label: itemLabel, icon: Icon}) => <button key={id} className={view === id ? 'active' : ''} onClick={() => choose(id)}><Icon size={18} /><span>{itemLabel}</span>{view === id && <ChevronRight size={14} />}</button>)}</div>;
  const visibleSkeletons = widgets[view]?.filter(item => !preferences.hiddenWidgets.includes(item.id)) ?? [];

  return <PreferenceContext.Provider value={{view, preferences}}><div className="app-shell">
    <aside className={menuOpen ? 'sidebar open' : 'sidebar'}><div className="brand"><span className="brand-glyph">A</span><div><strong>AHSAN <em>OS</em></strong><small>VERSION 2 · COMMAND CENTER</small></div><button className="mobile-close" onClick={() => setMenuOpen(false)} aria-label="Close navigation"><X /></button></div><nav>{navGroup('NOW', grouped.daily)}{navGroup('REFLECT', grouped.reflect)}{navGroup('CONTROL', grouped.control)}</nav><div className="sidebar-foot"><div><ShieldCheck size={16} /><span><strong>Private workspace</strong><small>{displayName}</small></span></div><p>PostgreSQL is canonical.<br />Obsidian is the human-readable brain.</p></div></aside>
    {menuOpen && <button className="scrim" aria-label="Close navigation" onClick={() => setMenuOpen(false)} />}
    <main className="main"><header className="topbar"><button className="menu-button" onClick={() => setMenuOpen(true)} aria-label="Open navigation"><Menu /></button><div className="breadcrumb"><span>Ahsan OS</span><ChevronRight size={14} /><strong>{navigation.find(item => item.id === view)?.label}</strong></div><div className="top-actions"><button onClick={() => persistPreferences({...preferences, theme: preferences.theme === 'dark' ? 'light' : 'dark'})} aria-label="Toggle theme">{preferences.theme === 'dark' ? <Sun size={17} /> : <Moon size={17} />}</button><button onClick={() => setDrawerOpen(true)} aria-label="Customize widgets"><Settings2 size={17} /></button><div className="top-status"><span className={current.error ? 'offline' : 'online'} />{current.error ? 'Core unavailable' : current.loading ? 'Checking Core' : 'Live from Core'}</div></div></header>
      <div className="workspace"><section className="page-intro"><div><span className="micro accent">{copy.eyebrow}</span><h1>{copy.title}</h1><p>{copy.description}</p></div><div className="page-actions"><button className="secondary" onClick={() => setDrawerOpen(true)}><Plus size={15} /> Widgets</button><button className="refresh" onClick={() => void load(view, true)} disabled={current.loading}><RefreshCw className={current.loading ? 'spin' : ''} size={16} />Refresh</button></div></section>
        {!signedIn ? <div className="access-panel"><ShieldCheck size={29} /><div><h2>This command center is private.</h2><p>Sign in with ChatGPT to view your Ahsan OS data.</p></div><a href={signInUrl} target="_top">Sign in</a></div>
          : current.error && !current.data ? <div className="error-panel"><span><CircleAlert /></span><div><h2>Core connection is not ready</h2><p>{current.error}</p><small>The dashboard never invents placeholder values. Existing integrations keep running independently.</small></div><button onClick={() => void load(view, true)}>Try again</button></div>
            : current.loading && !current.data ? <div className="loading-grid">{visibleSkeletons.length ? visibleSkeletons.map(item => <div className={`skeleton-${item.size}`} key={item.id} />) : Array.from({length: 4}, (_, index) => <div key={index} />)}</div>
              : current.data ? <>{current.error && <div className="stale-banner"><CircleAlert size={15} /> Showing the last successful snapshot because refresh failed.</div>}{renderView(view, current.data, () => void load(view, true))}</> : null}
        <footer><span>AHSAN OS V2</span><p>Evidence-driven · operating day ends at 06:00 · personal prototype</p></footer></div>
    </main>
    {drawerOpen && <><button className="drawer-scrim" aria-label="Close widgets" onClick={() => setDrawerOpen(false)} /><WidgetDrawer view={view} preferences={preferences} update={persistPreferences} close={() => setDrawerOpen(false)} /></>}
  </div></PreferenceContext.Provider>;
}
