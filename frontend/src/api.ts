// FastAPI(/ask, /docs/...)와 주고받는 데이터의 모양. backend/api/service.py의 ask()와 짝이다.

// 빈 값 = 화면과 같은 주소 (Phase 11-3). 개발: Vite가 API 경로를 8000으로 전달한다 (vite.config.ts).
// 배포: FastAPI가 화면과 API를 같이 준다. 같은 주소여야 로그인 쿠키가 요청에 따라간다
export const API_URL = import.meta.env.VITE_API_URL ?? "";

// ---------- 로그인 (Phase 11-3, docs/design/auth.md) ----------

export type Quota = { used: number; limit: number | null; resets_at: string }; // limit null = 무제한
export type User = {
  id: number; email: string; name: string | null; plan: "free" | "unlimited"; is_admin: boolean;
  usage?: { question: Quota; upload: Quota }; // GET /me가 준다 (Phase 11-3 사용량 한도)
};

/** 서버 오류 응답 -> ApiError. detail이 글자면 그대로, 객체면 그 message (예: 429 한도 초과) */
async function apiError(res: Response): Promise<ApiError> {
  const text = await res.text();
  let detail: unknown = text;
  try {
    detail = JSON.parse(text).detail ?? text;
  } catch {
    /* JSON이 아니면 글자 그대로 */
  }
  const message = typeof detail === "string" ? detail : ((detail as { message?: string }).message ?? text);
  return new ApiError(res.status, message || `${res.status} ${res.statusText}`);
}

// 세션이 끝났을 때(401) 화면을 로그인으로 돌린다. AuthGate가 등록한다
let onUnauthorized: (() => void) | null = null;
export function setUnauthorizedHandler(handler: (() => void) | null) {
  onUnauthorized = handler;
}
function noteStatus(status: number) {
  if (status === 401 && onUnauthorized) onUnauthorized();
}

/** 지금 로그인한 사용자. 로그인 전이면 null (401을 오류로 보지 않는다). */
export async function getMe(): Promise<User | null> {
  const res = await fetch(`${API_URL}/me`);
  if (res.status === 401) return null;
  if (!res.ok) throw new ApiError(res.status, await res.text());
  return res.json();
}

async function authPost(path: string, body: object): Promise<User> {
  const res = await fetch(`${API_URL}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = await res.text();
    try {
      detail = JSON.parse(detail).detail ?? detail;
    } catch {
      /* 글자 그대로 */
    }
    throw new ApiError(res.status, typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return res.json();
}

export const login = (email: string, password: string) => authPost("/auth/login", { email, password });
export const signup = (email: string, password: string, inviteCode: string, name?: string) =>
  authPost("/auth/signup", { email, password, invite_code: inviteCode, name: name || null });
export async function logout(): Promise<void> {
  await fetch(`${API_URL}/auth/logout`, { method: "POST" });
}

export type Box = [number, number, number, number]; // [x0, y0, x1, y1], PDF 포인트, 왼쪽 위가 원점

export type Highlight = {
  page: number;
  bbox: Box;
  level: "block" | "exact"; // block: 청크 전체(연하게), exact: 숫자가 있는 행(진하게)
};

export type Source = {
  // document: 표지 (결산일의 출처), registry: 이 앱의 회사 목록 ('없다'의 출처, PDF가 없다)
  kind: "chunk" | "computed" | "document" | "registry";
  doc_id: string;
  label: string; // "FY2025 10-K p47" 또는 "COMPUTED from FY2025 10-K"
  page: number;
  heading: string;
  text?: string; // computed일 때만: 코드가 계산한 브리지 표
  highlights: Highlight[];
};

export type Sentence = {
  text: string;
  inferred: boolean; // 리포트가 말한 게 아니라 모델이 계산/추론한 문장
  citations: string[];
};

export type AskResponse = {
  question: string;
  status: "answered" | "partial" | "no_evidence";
  missing: string;
  sentences: Sentence[];
  sources: Record<string, Source>;
  route: { docs: string[]; decomposed: boolean; drivers: string[] };
  problems: string[];
  answer_id?: number | null; // 서버가 저장한 답의 id (Phase 10-7)
};

export async function ask(question: string, companyId: string): Promise<AskResponse> {
  const res = await fetch(`${API_URL}/ask`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, company_id: companyId }), // 회사 경계 (decision 036)
  });
  if (!res.ok) {
    noteStatus(res.status);
    throw await apiError(res);
  }
  return res.json();
}

// ---------- 회사 비교 (POST /compare/stream, Phase 10-5) ----------

export type TraceStep = {
  step: number;
  tool: string;
  arguments: Record<string, unknown>;
  ms: number;
  error: string | null;
  repeated: boolean;
};

export type CompareResponse = {
  question: string;
  company_ids: string[];
  status: "answered" | "partial" | "no_evidence";
  missing: string;
  unavailable: string[]; // 물었지만 이 앱에 없는 회사·지표
  notes: string[]; // 코드가 붙인 확인 (예: 결산일 차이)
  stopped: string | null; // 단계 상한이나 시간 예산에 걸렸으면 그 이유
  problems: string[]; // 코드 검사에 걸린 것
  sentences: Sentence[];
  sources: Record<string, Source>;
  trace: TraceStep[];
  answer_id?: number | null;
};

export type AgentEvent =
  | { type: "start"; companies: string[] }
  | { type: "thinking"; step: number; stopped?: string | null }
  | { type: "tool_started"; step: number; tool: string; arguments: Record<string, unknown> }
  | ({ type: "tool_done" } & TraceStep)
  | { type: "answer"; answer: CompareResponse }
  | { type: "error"; message: string };

/** 서버가 보내는 이벤트를 받는 대로 onEvent에 넘긴다. EventSource는 GET만 되므로 fetch로 읽는다. */
export async function streamCompare(question: string, companyIds: string[], onEvent: (e: AgentEvent) => void,
                                    signal?: AbortSignal): Promise<void> {
  const res = await fetch(`${API_URL}/compare/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, company_ids: companyIds }),
    signal,
  });
  if (!res.ok || !res.body) {
    noteStatus(res.status);
    throw await apiError(res);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    // 이벤트 하나는 빈 줄로 끝난다. 한 번에 반쪽만 올 수도 있으니 끝난 것만 꺼내고 나머지는 남긴다
    let end: number;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const chunk = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      for (const line of chunk.split("\n")) {
        if (line.startsWith("data: ")) onEvent(JSON.parse(line.slice(6)) as AgentEvent);
      }
    }
  }
}

/** 질문에서 이 앱에 있는 회사를 찾는다 (체크박스 자동 선택). LLM이 아니라 이름·티커 비교: 빠르고 늘 같다.
 *  대소문자는 보지 않는다: 사용자는 'lam', 'Lam', 'LAM'을 가리지 않고 쓴다.
 *  - 전체 이름, 티커, 이름의 첫 단어('Lam', 'Valero')
 *  - 다만 첫 단어가 흔한 영어 단어면('Applied', 'General', 'First') 소문자로는 찾지 않는다:
 *    'applied force'의 applied는 회사가 아니다. 대문자로 쓰거나 전체 이름·티커로 쓰면 찾는다 */
const COMMON_WORDS = new Set([
  "applied", "general", "first", "american", "united", "national", "international", "global", "advanced",
  "best", "home", "target", "progressive", "ross", "public", "texas", "southern", "western", "eastern",
  "northern", "central", "capital", "digital", "energy", "health", "royal", "standard", "intel",
]);

export function detectCompanies(question: string, companies: Pick<Company, "company_id" | "name" | "ticker">[]): string[] {
  const escape = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const has = (word: string, flags: string) => new RegExp(`(^|[^A-Za-z0-9])${escape(word)}($|[^A-Za-z0-9])`, flags).test(question);
  return companies.filter((c) => {
    const first = c.name.split(/\s+/)[0];
    const firstFlags = COMMON_WORDS.has(first.toLowerCase()) ? "" : "i"; // 흔한 단어면 대소문자를 본다
    return has(c.name, "i") || (c.ticker && has(c.ticker, "i")) || (first.length >= 3 && has(first, firstFlags));
  }).map((c) => c.company_id);
}

// ---------- 답변 기록 (GET /answers, Phase 10-7) ----------

export type SavedAnswer = {
  id: number;
  kind: "ask" | "compare";
  company_ids: string[];
  question: string;
  status: "answered" | "partial" | "no_evidence";
  created_at: string;
  stale: boolean; // 그 뒤 문서가 바뀌었다 (올림, 지움, 다시 처리): 답을 보여 주지 않고 다시 묻게 한다
};

export const listAnswers = (kind: "ask" | "compare", companyId?: string) =>
  getJson<SavedAnswer[]>(`/answers?kind=${kind}${companyId ? `&company_id=${encodeURIComponent(companyId)}` : ""}`);
export const getAnswer = <T,>(id: number) => getJson<SavedAnswer & { response: T }>(`/answers/${id}`);
/** 내 기록 하나 지우기 (서버는 남의 기록이면 404) */
export const deleteAnswer = (id: number) => request<void>(`/answers/${id}`, { method: "DELETE" });
/** 내 기록 모두 지우기: ask는 그 폴더만, compare는 전부 */
export const clearAnswers = (kind: "ask" | "compare", companyId?: string) =>
  request<{ deleted: number }>(`/answers?kind=${kind}${companyId ? `&company_id=${encodeURIComponent(companyId)}` : ""}`,
                               { method: "DELETE" });

// ---------- 내 계정 (Phase 11-3) ----------
export const updateMe = (name: string) => sendJson<User>("PATCH", "/me", { name });
export const changePassword = (currentPassword: string, newPassword: string) =>
  sendJson<User>("POST", "/me/password", { current_password: currentPassword, new_password: newPassword });

/** 같은 질문인가: 대소문자, 앞뒤 공백, 끝의 물음표는 무시한다 */
export const sameQuestion = (a: string, b: string) => {
  const norm = (q: string) => q.trim().toLowerCase().replace(/[\s?]+$/, "").replace(/\s+/g, " ");
  return norm(a) === norm(b);
};

/** '2026-12-08T19:14:49+00:00' -> 'Dec 8, 11:14 AM' (사용자의 시간대) */
export const whenText = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

export const pdfUrl = (docId: string) => `${API_URL}/docs/${docId}/pdf`;

/** 출처를 열 때 처음 보여 줄 페이지와 높이: 진한 하이라이트가 있으면 그 첫 번째, 없으면 첫 블록. */
export function firstTarget(source: Source): { page: number; y: number } {
  const exact = source.highlights.find((h) => h.level === "exact");
  const first = exact ?? source.highlights[0];
  return first ? { page: first.page, y: first.bbox[1] } : { page: source.page, y: 0 };
}

// ---------- 대시보드 (GET /reports/{doc_id}/summary) ----------

/** 숫자와 함께 오는 단위. 숫자는 PDF에 적힌 그대로 오고, 화면이 표시할 때만 바꾼다 (decision 038). */
export type Unit = "USD_millions" | "USD_thousands" | "USD_per_share" | "percent" | string;

export type Kpi = {
  item: string;
  name: string;
  kind: "usd" | "pct" | "per_share";
  unit: Unit;
  current: number;
  prior: number;
  change: number;
  change_pct?: number | null;
  computed: boolean; // 손익계산서에 없는 값(매출총이익률)을 코드가 계산했나
  source: Source;
};

export type Bar = {
  item: string;
  label: string;
  kind: "total" | "up" | "down";
  start: number; // 막대 아래(또는 위) 끝: 앞 막대가 끝난 높이
  end: number;
  value: number; // total이면 순이익, 아니면 기여도
  question?: string; // "Why?" 버튼이 Ask 탭에 넘길 질문
  source: Source;
};

export type Summary = {
  doc_id: string;
  label: string;
  year: number;
  kpis: Kpi[];
  waterfall: { year: number; prior_year: number; change: number; bars: Bar[]; unit: Unit };
};


/** 서버가 준 오류 메시지를 그대로 보여 준다 (FastAPI는 {"detail": ...}로 보낸다). */
async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, init);
  if (!res.ok) {
    noteStatus(res.status);
    throw await apiError(res);
  }
  if (res.status === 204) return undefined as T; // 지우기: 돌려줄 내용이 없다
  return res.json();
}

export class ApiError extends Error {
  status: number; // 422 = 표지에서 연도를 못 읽음, 409 = 같은 연도의 다른 파일 ...
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

const getJson = <T,>(path: string) => request<T>(path);
const sendJson = <T,>(method: string, path: string, body: unknown) =>
  request<T>(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export const getSummary = (docId: string) => getJson<Summary>(`/reports/${docId}/summary`);

// ---------- 회사 폴더와 업로드 (Phase 9, backend/api/uploads.py) ----------

export type Company = {
  company_id: string;
  name: string;
  ticker: string | null;
  documents: Record<string, number>; // 상태별 문서 수
  deleting?: number; // 1이면 지우는 중: 문서를 다 지우면 워커가 폴더도 지운다
  shared?: boolean; // 공유 샘플: 로그인한 누구나 본다 (Phase 11-3)
  read_only?: boolean; // 이 사용자는 바꿀 수 없다 (공유 샘플은 관리자만 바꾼다): 업로드, 이름, 지우기 버튼을 감춘다
};

export const STEPS = ["uploaded", "parsing", "chunking", "indexing", "extracting", "ready"] as const;
export type Status = (typeof STEPS)[number] | "failed" | "deleting";

export type Doc = {
  doc_id: string;
  company_id: string;
  company: string;
  doc_type: string;
  fiscal_year: number | null;
  period_end: string | null;
  status: Status;
  error: string | null;
  warning: string | null;
  title: string | null; // 사용자가 붙인 이름 (없으면 FY2025 10-K)
  replaces: string | null; // 옮기는 중: 이 문서가 ready가 되면 지워질 옛 문서
  file: string; // uploads/...면 사용자가 올린 파일 (지울 수 있다)
  updated_at: string;
};

export type Detected = {
  doc_type: string | null;
  fiscal_year: number | null;
  period_end: string | null;
  company_name: string | null;
  missing: string[];
};

export type UploadResult = { document: Doc; created: boolean; detected: Detected };

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
/** 서버의 registry.doc_label과 같은 규칙: 'FY2025 10-K', 'FY2026 10-Q (Sep 2026)' (10-Q는 한 해에 세 개) */
export const docLabel = (d: Pick<Doc, "fiscal_year" | "doc_type"> & { title?: string | null; period_end?: string | null }) => {
  if (d.title) return d.title;
  const base = `FY${d.fiscal_year ?? "?"} ${d.doc_type}`;
  if (!d.doc_type.startsWith("10-Q") || !d.period_end) return base;
  return `${base} (${MONTHS[Number(d.period_end.slice(5, 7)) - 1]} ${d.period_end.slice(0, 4)})`;
};
// 기본 제공 문서는 지우지 않는다. 처리 중인 문서도 지울 수 있다 = 업로드 취소 (decision 040)
export const canDelete = (d: Doc) => d.file.startsWith("uploads/") && d.status !== "deleting";
export const isWorking = (d: Doc) => d.status !== "ready" && d.status !== "failed";

export const listCompanies = () => getJson<Company[]>("/companies");
export const createCompany = (company_id: string, name: string, ticker?: string) =>
  sendJson<Company>("POST", "/companies", { company_id, name, ticker: ticker || null });
export const listCompanyDocs = (companyId: string) => getJson<Doc[]>(`/companies/${companyId}/documents`);
/** 관리자만: 내 폴더를 공유 샘플로 (shared=true), 또는 다시 내 비공개 폴더로 */
export const shareCompany = (companyId: string, shared: boolean) =>
  sendJson<Company>("POST", `/companies/${companyId}/share`, { shared });
export const renameCompany = (companyId: string, name: string, ticker: string) =>
  sendJson<Company>("PATCH", `/companies/${companyId}`, { name, ticker: ticker || null });
export const deleteCompany = (companyId: string) => request<unknown>(`/companies/${companyId}`, { method: "DELETE" });
export const renameDoc = (docId: string, title: string) => sendJson<Doc>("PATCH", `/documents/${docId}`, { title });
export const deleteDoc = (docId: string) => request<unknown>(`/documents/${docId}`, { method: "DELETE" });
export const moveDoc = (docId: string, companyId: string) =>
  sendJson<{ doc_id: string; company_id: string }>("POST", `/documents/${docId}/move`, { company_id: companyId });
export const retryDoc = (docId: string) => sendJson<unknown>("POST", `/documents/${docId}/retry`, {});
export const correctDoc = (docId: string, change: { fiscal_year?: number; period_end?: string }, note: string) =>
  sendJson<unknown>("PATCH", `/documents/${docId}`, { ...change, note });
export const sendFeedback = (kind: "answer" | "number" | "metadata" | "other", message: string,
                             docId: string | null, context: Record<string, unknown>) =>
  sendJson<{ id: number }>("POST", "/feedback", { kind, message, doc_id: docId, context });

export function uploadDoc(companyId: string, file: File, fiscalYear?: number): Promise<UploadResult> {
  const form = new FormData(); // multipart: 파일은 JSON으로 보낼 수 없다
  form.append("file", file);
  if (fiscalYear) form.append("fiscal_year", String(fiscalYear));
  return request<UploadResult>(`/companies/${companyId}/documents`, { method: "POST", body: form });
}

// ---------- 숫자 표기 ----------

const SCALE: Record<string, number> = { USD_millions: 1e6, USD_thousands: 1e3 };

/** 금액을 실제 달러로 바꾼 뒤 크기에 맞는 단위로: $18.4B, $599.9M, $812K.
    회사마다 보고 단위가 달라도(AMAT 백만, Lam 천) 화면에서는 같은 모양이 된다. */
export function formatMoney(value: number, unit: Unit): string {
  const dollars = Math.abs(value) * (SCALE[unit] ?? 1);
  const sign = value < 0 ? "-" : "";
  if (dollars >= 1e9) return `${sign}$${(dollars / 1e9).toFixed(dollars >= 1e11 ? 0 : 1)}B`;
  if (dollars >= 1e6) return `${sign}$${(dollars / 1e6).toFixed(dollars >= 1e8 ? 0 : 1)}M`;
  if (dollars >= 1e3) return `${sign}$${Math.round(dollars / 1e3)}K`;
  return `${sign}$${Math.round(dollars)}`;
}

/** 지표 표기: 비율은 %, EPS는 소수 둘째 자리, 금액은 formatMoney. 음수 부호는 통화 기호 앞에. */
export function formatValue(value: number, kind: Kpi["kind"], unit: Unit): string {
  const sign = value < 0 ? "-" : "";
  const abs = Math.abs(value);
  if (kind === "pct") return `${sign}${abs.toFixed(1)}%`;
  if (kind === "per_share") return `${sign}$${abs.toFixed(2)}`;
  return formatMoney(value, unit);
}

/** 축 이름에 쓰는 단위 설명 */
export const unitName = (unit: Unit) =>
  unit === "USD_thousands" ? "USD thousands" : unit === "USD_millions" ? "USD millions" : unit;