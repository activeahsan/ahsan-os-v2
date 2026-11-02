export const dashboardViews = [
  'today',
  'pillars',
  'finance',
  'trends',
  'calendar',
  'coach',
  'insights',
  'history',
  'connections',
  'privacy',
  'system',
] as const;

export type DashboardView = (typeof dashboardViews)[number];

export type Metric = {
  name: string;
  value: number | string | null;
  unit: string | null;
  source: string;
  confidence: number;
};

export type Commitment = {
  id: string;
  title: string;
  pillar?: string | null;
  status: string;
  scheduled_start?: string | null;
  start?: string | null;
  end?: string | null;
};

export type DailyPulse = {
  mood: number | null;
  energy: number | null;
  stress: number | null;
  context_tag: string | null;
  timing: 'prework' | 'retrospective';
};

export type ContextLoad = {
  score: number | null;
  coverage: number;
  components: Record<string, number | null>;
  mood: number | null;
  timing: string | null;
};

export type TodayData = {
  operational_date: string;
  timezone: string;
  metrics: Metric[];
  commitments: Commitment[];
  daily_pulse: DailyPulse | null;
  context_load: ContextLoad;
};

export type PillarsData = {
  window_days: number;
  event_counts: Record<string, number>;
  coverage_days: number;
};

export type TrendsData = {
  series: Array<{date: string; name: string; value: number | string | null; unit: string | null; source: string}>;
  coverage_days: number;
};

export type Analysis = {
  analysis_id: string;
  outcome_key: string;
  model_version: string;
  status: string;
  eligible_days: number;
  training_days: number;
  holdout_days: number;
  coverage: number;
  validation: {percentages_unlocked?: boolean; predictive_lift?: number; reason?: string | null; [key: string]: unknown};
  attributions: Array<{
    id: string;
    factor_key: string;
    direction: string;
    contribution_low: number | null;
    contribution_high: number | null;
    confidence: number;
    matched_days: number;
    coverage: number;
    status: string;
    evidence_event_ids: string[];
    counterevidence_event_ids: string[];
  }>;
};

export type ReportRevision = {
  revision_id: string;
  revision_number: number;
  revision_type: string;
  change_summary: string;
  local_context_status: string;
  model_version: string;
  scoring_version: string;
  published_at: string;
  content: {
    period: Record<string, unknown>;
    summary: Record<string, number | string | null | Record<string, number>>;
    metrics: Record<string, {total: number; average: number; median: number; observations: number; coverage_days: number; sources: string[]}>;
    context: {abstract_labels: Record<string, number>; daily_load: Array<{date: string; score: number | null; coverage: number}>; local_context_status: string};
    coverage: {events: number; daily_pulse: number; warning: string | null};
  };
};

export type Report = {
  report_id: string;
  period_type: string;
  period_start: string;
  period_end: string;
  state: string;
  local_context_status: string;
  published_at: string | null;
  latest_revision: ReportRevision | null;
  revision_count: number;
};

export type Regime = {
  id: string;
  type: string;
  start_date: string;
  end_date: string | null;
  status: string;
  explanation: string;
  comparison_effect: Record<string, unknown>;
};

export type CoachData = {
  reports: Report[];
  regimes: Regime[];
  analyses: Analysis[];
  context_load: ContextLoad;
};

export type InsightsData = {
  insights: Array<{
    id: string;
    hypothesis: string;
    supporting_event_ids: string[];
    counterevidence_event_ids: string[];
    confidence: number;
    matched_days: number;
    missing_data_coverage: number;
    status: string;
  }>;
  analyses?: Analysis[];
};

export type HistoryData = {
  events: Array<{
    event_id: string;
    event_type: string;
    source: string;
    operational_date: string;
    privacy_class: string;
    payload: Record<string, unknown>;
    confidence: number;
    supersedes_event_id: string | null;
    created_at: string;
  }>;
};

export type ConnectionsData = {
  connections: Array<{
    integration: string;
    status: string;
    last_attempt_at: string | null;
    last_success_at: string | null;
    failure_category: string | null;
    manual_intervention_required: boolean;
    details: Record<string, unknown>;
  }>;
};

export type PrivacyData = {
  pending_envelopes: number;
  next_expiration: string | null;
  default_retention_days: number;
  maximum_vacation_days: number;
};

export type SystemData = {
  pending_jobs: number;
  jobs_with_errors: number;
  openai_estimated_month_usd: number;
  openai_alert_usd: number;
  openai_hard_ceiling_usd: number;
};

export type ViewDataMap = {
  finance: {timezone: string; operational_date: string};
  today: TodayData;
  pillars: PillarsData;
  trends: TrendsData;
  calendar: {commitments: Commitment[]};
  coach: CoachData;
  insights: InsightsData;
  history: HistoryData;
  connections: ConnectionsData;
  privacy: PrivacyData;
  system: SystemData;
};

export type ViewData = ViewDataMap[DashboardView];

export type DashboardPreferences = {
  version: 1;
  theme: 'dark' | 'light';
  hiddenWidgets: string[];
  widgetOrder: Record<string, string[]>;
};

export const defaultPreferences: DashboardPreferences = {
  version: 1,
  theme: 'dark',
  hiddenWidgets: [],
  widgetOrder: {},
};
