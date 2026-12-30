export type Fixture = 'good' | 'faulty'
export type ProjectFixture = `project:${string}`
export type RunFixture = Fixture | ProjectFixture
export interface ImportedProject { id: string; name: string; revision: string; checks_count: number; created_at: string }
export interface ProjectRevision extends ImportedProject { parent_revision: string | null }
export interface ProjectCheck {
  id: string
  title: string
  type: string
  test_id?: string
  expected?: string
  action_test_id?: string
  input_test_id?: string
  value?: string
}
export interface ProjectImport { name: string; html: string; checks: ProjectCheck[] }
export const isProjectFixture = (fixture: string): fixture is ProjectFixture => fixture.startsWith('project:')
export const projectIdFromFixture = (fixture: RunFixture) => isProjectFixture(fixture) ? fixture.slice('project:'.length) : ''
export const projectHref = (id: string) => '/api/projects/' + encodeURIComponent(id)
export const projectRevisionsHref = (id: string) => projectHref(id) + '/revisions'
export type ModelMode = 'mock' | 'live'
export interface EvidenceEvent { type: string; message: string; ts: string; seq?: number }
export interface VerificationCase {
  id: string
  title: string
  status: string
  expected?: string
  actual?: string
  evidence?: string[]
}
export interface RequirementRef { case_id: string; requirement_id: string; source: string; start_line: number; end_line: number }
export interface EvidenceManifestFile { filename: string; bytes: number; sha256: string }
export interface ModelAdvisoryIssue { case_id: string; priority: string; category: string }
export interface ModelTriage {
  status?: string
  functional_status?: string
  calls?: number
  input_tokens?: number
  output_tokens?: number
  issues?: ModelAdvisoryIssue[]
}
export interface RunMetadata {
  fixture_revision?: string
  project?: { id: string; name: string; revision: string }
  requirement_refs?: RequirementRef[]
  evidence_manifest?: EvidenceManifestFile[]
  model_triage?: ModelTriage
}
export interface Run {
  id: string
  fixture: RunFixture
  status: string
  model_mode: ModelMode
  created_at: string
  cases?: VerificationCase[]
  events?: EvidenceEvent[]
  error?: string
  error_message?: string
  metadata?: RunMetadata
}
export interface Health { status?: string; live_configured?: boolean }
export const base = (id: string) => '/api/runs/' + encodeURIComponent(id)
export const artifactHref = (id: string, filename: string) => base(id) + '/artifacts/' + encodeURIComponent(filename)
export function runProjectRevision(run?: Run | null) {
  if (!run || !isProjectFixture(run.fixture)) return ''
  const digest = run.metadata?.project?.revision ?? run.metadata?.fixture_revision
  return digest && /^[a-f0-9]{64}$/.test(digest) ? digest : ''
}

export class ApiError extends Error {
  readonly status: number
  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

// Session material is deliberately memory-only. Every protected mutation stays
// on the workbench origin and binds the current server-issued CSRF token.
let csrfToken: string | undefined
let sessionGeneration=0
let protectedSession=false
export const AUTH_LOST_EVENT='shipready:auth-lost'
export function configureApiSession(token: string|undefined, protectedMode:boolean) {
  csrfToken=token;protectedSession=protectedMode;++sessionGeneration
}
export async function api<T>(url: string, init?: RequestInit): Promise<T> {
  const generation=sessionGeneration
  const target=new URL(url,window.location.origin)
  if(target.origin!==window.location.origin||!target.pathname.startsWith('/api/'))throw new Error('请求不属于当前 ShipReady 工作台。')
  const headers=new Headers(init?.headers)
  headers.set('Accept','application/json')
  headers.delete('X-ShipReady-CSRF')
  const mutation=!['GET','HEAD','OPTIONS'].includes((init?.method||'GET').toUpperCase())
  if(mutation&&csrfToken)headers.set('X-ShipReady-CSRF',csrfToken)
  let res: Response
  try {
    res = await fetch(target.pathname+target.search, { ...init, credentials:'same-origin', redirect:'error', cache:'no-store',
      signal: init?.signal ?? AbortSignal.timeout(9000), headers })
  } catch (e) {
    if (e instanceof DOMException && e.name === 'AbortError') throw e
    throw new Error('无法连接验收服务，请确认后端已启动。')
  }
  if(generation!==sessionGeneration)throw new DOMException('工作台会话已切换。','AbortError')
  if(res.status===401&&protectedSession&&!target.pathname.startsWith('/api/v6/auth/')){
    configureApiSession(undefined,false)
    window.dispatchEvent(new Event(AUTH_LOST_EVENT))
    throw new ApiError('会话已失效，请重新登录。',401)
  }
  let value: unknown
  try { value = await res.json() } catch {
    throw new Error(res.ok ? '服务没有返回有效的 JSON。' : '服务未就绪（HTTP ' + res.status + '）。')
  }
  if(generation!==sessionGeneration)throw new DOMException('工作台会话已切换。','AbortError')
  if (!res.ok) {
    const body = value as { detail?: unknown; message?: unknown } | null
    const reason = body?.detail ?? body?.message
    const validation = Array.isArray(reason) ? reason.flatMap(item => {
      if (typeof item?.msg !== 'string') return []
      const field = Array.isArray(item.loc) ? item.loc.filter((part: unknown) => part !== 'body').join('.') : ''
      return [field ? field + '：' + item.msg : item.msg]
    }).slice(0, 3).join('；') : ''
    const nested=reason&&typeof reason==='object'&&!Array.isArray(reason)&&typeof (reason as {detail?:unknown}).detail==='string'?(reason as {detail:string}).detail:''
    throw new ApiError(typeof reason === 'string' ? reason : nested || validation || '请求未成功（HTTP ' + res.status + '）。', res.status)
  }
  return value as T
}

export type ComparisonCategory = 'REGRESSION' | 'FIXED' | 'STILL_FAILING' | 'UNCHANGED_PASS' | 'INCOMPARABLE' | 'QUARANTINED'
export interface FlakyCaseSummary {
  case_id: string; pass: number; fail: number; blocked_unverified: number; other_unconfirmed: number;
  valid_runs: number; suspected_flaky: boolean; quarantined: boolean; sample_run_ids: string[]
}
export interface FlakySummary {
  runs_finished: number; cases: FlakyCaseSummary[]; suspected_count: number; quarantined_count: number
}
export interface FlakyBatch {
  batch_id: string; source_run_id: string; fixture: string; revision?: string | null; model_mode: string;
  times: number; case_ids?: string[] | null; run_ids: string[]; runs: { id: string; status: string }[];
  status: 'running' | 'completed' | 'stopped'; summary: FlakySummary
}
export interface FlakyQuarantine {
  scope: string; case_id: string; reason: string; sample_run_ids: string[];
  active: boolean; created_at: string; updated_at: string; released_at?: string | null
}
export interface ComparedCase {
  id: string
  title: string
  category: ComparisonCategory
  baseline_status?: string | null
  current_status?: string | null
  reason?: string | null
  reason_code?: string | null
  baseline_requirement_id?: string | null
  current_requirement_id?: string | null
  baseline_evidence?: string[]
  current_evidence?: string[]
}
export interface RunComparison {
  baseline_id: string
  current_id: string
  status: 'COMPARED' | 'PARTIAL' | 'INCOMPARABLE'
  counts?: Partial<Record<ComparisonCategory, number>>
  cases: ComparedCase[]
  reason?: string | null
  metadata?: {
    baseline_model_mode?: ModelMode; current_model_mode?: ModelMode; mixed_model_modes?: boolean; functional_only?: boolean;
    baseline_project_revision?: string | null; current_project_revision?: string | null; cross_project_revisions?: boolean
  }
}
export const comparisonHref = (currentId: string, baselineId: string, format: 'json' | 'md' = 'json') =>
  base(currentId) + (format === 'md' ? '/compare.md?' : '/compare?') + new URLSearchParams({ baseline: baselineId }).toString()
