// 두 탭이 오른쪽 PDF 뷰어 하나를 같이 쓴다.
// - Dashboard: 지표 카드와 워터폴. 누르면 숫자가 있는 행을 칠한다.
// - Ask: 질문 -> 답변. 문장이나 출처를 누르면 근거를 칠한다.
// 두 탭은 숨기기만 하고 없애지 않는다: 탭을 오가도 고른 막대, 질문, 답변이 그대로 남는다.
// 가운데 경계선은 끌어서(또는 키보드 ←/→) 두 칸의 폭을 바꾼다. 마지막 폭은 브라우저에 기억해 둔다.
//
// Phase 10-5: Compare 탭. 폴더와 상관없이 여러 회사를 고른다 (답은 하나만 둔다: 폴더마다가 아니다).
//
// Phase 9: 왼쪽 끝에 회사 폴더. 화면의 모든 것(문서, 대시보드, 질문)은 "지금 고른 폴더"의 것이다.
// - 처리 중인 문서의 폴링은 여기(App)에서 한다: 다른 폴더로 옮겨도 계속되고, 끝나면 배지가 바뀐다.
// - 답변은 폴더마다 따로 둔다: Lam에서 보낸 질문의 답이 AMAT 화면에 뜨지 않고, Lam으로 돌아오면 거기 있다.
import { useCallback, useEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";
import { AnswerPanel } from "./AnswerPanel";
import {
  ApiError, ask, clearAnswers, deleteAnswer, docLabel, getAnswer, getMe, isWorking, listAnswers, listCompanies,
  listCompanyDocs, streamCompare,
} from "./api";
import type { AskResponse, Company, CompareResponse, Doc, SavedAnswer, Source, User } from "./api";
import { ComparePanel } from "./ComparePanel";
import type { CompareState } from "./ComparePanel";
import { Dashboard } from "./Dashboard";
import { Folders } from "./Folders";
import Settings from "./Settings";
import { PdfViewer } from "./PdfViewer";
import "./App.css";

type Tab = "dashboard" | "ask" | "compare";
const EMPTY_COMPARE: CompareState = { answer: null, selected: null, loading: false, error: null, events: [],
                                      saved: [], savedAt: null };
type Toast = { id: number; text: string; kind: "ready" | "failed"; companyId: string };
const TOAST_MS = 8000;
// saved: 이 폴더의 답변 기록 (서버). savedAt: 지금 보이는 답이 저장된 답이면 그 시각 (Phase 10-7)
type AskState = { answer: AskResponse | null; selected: string | null; loading: boolean; error: string | null;
                  saved: SavedAnswer[] | null; savedAt: string | null };
const EMPTY_ASK: AskState = { answer: null, selected: null, loading: false, error: null, saved: null, savedAt: null };

/** 답에서 처음 열 출처: 첫 문장의 첫 출처 (PDF가 없는 registry는 건너뛴다) */
function firstSource(answer: { sentences?: { citations?: string[] }[]; sources?: Record<string, Source> }): string | null {
  const sources = answer.sources ?? {};
  return (answer.sentences ?? []).flatMap((s) => s.citations ?? [])
    .find((c) => sources[c] && sources[c].kind !== "registry") ?? null;
}
// 저장된 답을 화면이 그릴 수 있나. 모양이 다른 기록 하나가 앱 전체를 흰 화면으로 만들면 안 된다:
// 그릴 수 없는 기록은 복원하지 않고 건너뛴다 (열려고 누르면 오류 문구만)
function showable(r: unknown): boolean {
  const a = r as { sentences?: unknown; sources?: unknown } | null;
  return !!a && Array.isArray(a.sentences) && typeof a.sources === "object" && a.sources !== null;
}
const POLL_MS = 3000;
const RETRY_MS = 3000; // 서버에 닿지 않을 때 다시 시도하는 간격
const SPLIT_KEY = "split-left-pct";
const COMPANY_KEY = "company";
const TAB_KEY = "tab";
const SIDE_KEY = "folders-width"; // 사이드바 폭(px). 0이면 접힘
const SIDE_MIN = 150, SIDE_MAX = 360, SIDE_DEFAULT = 190;
const clampSide = (v: number) => Math.min(Math.max(v, SIDE_MIN), SIDE_MAX);
const clamp = (v: number) => Math.min(Math.max(v, 20), 80);

function savedSplit(): number {
  try {
    const v = Number(localStorage.getItem(SPLIT_KEY));
    return v ? clamp(v) : 42;
  } catch {
    return 42; // 저장소를 못 쓰는 환경에서도 화면은 뜨게
  }
}

function saved(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

/** user: 로그인한 사용자 (AuthGate가 넘긴다). 로그아웃하면 App이 통째로 사라져서 그 사람의 화면 상태도 같이 사라진다 */
export default function App({ user, onSignOut, onUserChange }: {
  user: User;
  onSignOut: () => void;
  onUserChange: (user: User) => void; // 이름이나 비밀번호를 바꾼 뒤 (Settings)
}) {
  const [settingsOpen, setSettingsOpen] = useState(false);
  // 질문, 비교, 업로드 뒤에 사용량을 다시 받는다 (오른쪽 위 '오늘 남은 질문')
  const refreshMe = () => { getMe().then((u) => u && onUserChange(u)).catch(() => { /* 다음에 */ }); };
  const q = user.usage?.question;
  const questionsLeft = q && q.limit !== null ? Math.max(0, q.limit - q.used) : null;
  // 새로고침해도 보던 탭으로 (Phase 10-7). 처음 여는 사람은 대시보드
  const [tab, setTabState] = useState<Tab>(() => {
    const t = saved(TAB_KEY);
    return t === "ask" || t === "compare" || t === "dashboard" ? t : "dashboard";
  });
  const setTab = (t: Tab) => {
    setTabState(t);
    try {
      localStorage.setItem(TAB_KEY, t);
    } catch {
      /* 기억하지 못해도 괜찮다 */
    }
  };
  const [companies, setCompanies] = useState<Company[]>([]);
  const [companyId, setCompanyId] = useState<string | null>(() => saved(COMPANY_KEY));
  const [docsByCompany, setDocsByCompany] = useState<Record<string, Doc[]>>({});
  const [asks, setAsks] = useState<Record<string, AskState>>({}); // 폴더마다 질문과 답변
  const [dashSources, setDashSources] = useState<Record<string, Source | null>>({}); // 폴더마다 고른 막대
  const [offline, setOffline] = useState(false); // 서버에 닿지 않는다: 스스로 다시 시도하고, 붙으면 사라진다
  const [sideW, setSideW] = useState(() => {
    const v = Number(saved(SIDE_KEY));
    return Number.isFinite(v) && saved(SIDE_KEY) !== null ? (v === 0 ? 0 : clampSide(v)) : SIDE_DEFAULT;
  });
  const lastSideW = useRef(sideW || SIDE_DEFAULT);
  const draggingSide = useRef(false);
  const [leftPct, setLeftPct] = useState(savedSplit);
  const mainRef = useRef<HTMLElement>(null);
  const dragging = useRef(false);
  const askSeq = useRef<Record<string, number>>({}); // 폴더마다 마지막으로 보낸 질문 번호
  const [compare, setCompare] = useState<CompareState>(EMPTY_COMPARE);
  const compareAbort = useRef<AbortController | null>(null);

  // ---- 폴더와 문서 목록 ----
  const refreshCompanies = useCallback(() =>
    listCompanies().then((list) => {
      setCompanies(list);
      setCompanyId((cur) => (cur && list.some((c) => c.company_id === cur) ? cur : list[0]?.company_id ?? null));
      return list;
    }), []);

  // 문서가 ready가 되면 대시보드가 새 목록(과 처리 시각)을 받아서 스스로 다시 그린다
  const [toasts, setToasts] = useState<Toast[]>([]);
  const toastId = useRef(0);
  const docsRef = useRef(docsByCompany); // 폴링 결과를 "직전 상태"와 비교해서 끝난 문서를 알린다
  useEffect(() => {
    docsRef.current = docsByCompany;
  }, [docsByCompany]);

  const notify = useCallback((text: string, kind: Toast["kind"], cid: string) => {
    const id = ++toastId.current;
    setToasts((prev) => [...prev, { id, text, kind, companyId: cid }]);
    setTimeout(() => setToasts((prev) => prev.filter((t) => t.id !== id)), TOAST_MS);
  }, []);

  const refreshDocs = useCallback((cid: string) =>
    listCompanyDocs(cid).then((docs) => {
      const before = docsRef.current[cid];
      if (before) { // 처음 받는 목록은 비교하지 않는다 (새로고침할 때마다 알림이 쏟아지지 않게)
        for (const d of docs) {
          const old = before.find((b) => b.doc_id === d.doc_id);
          if (old && isWorking(old) && !isWorking(d)) {
            notify(d.status === "ready" ? `${d.company}: ${docLabel(d)} is ready` : `${d.company}: ${docLabel(d)} failed`,
                   d.status === "ready" ? "ready" : "failed", cid);
          }
        }
      }
      setDocsByCompany((prev) => ({ ...prev, [cid]: docs }));
    }), [notify]);

  const refreshAll = useCallback(async () => {
    const list = await refreshCompanies();
    await Promise.all(list.map((c) => refreshDocs(c.company_id)));
  }, [refreshCompanies, refreshDocs]);

  useEffect(() => {
    // 처음 열 때 서버에서 받는다: 새로고침해도 처리 중인 문서를 다시 찾아 폴링을 이어 간다
    refreshAll().catch(() => setOffline(true));
  }, [refreshAll]);

  // 서버가 아직 안 켜졌거나 재시작 중이면: 사용자가 새로고침할 필요 없이 몇 초마다 다시 붙어 본다
  useEffect(() => {
    if (!offline) return;
    const timer = setInterval(() => {
      refreshAll().then(() => setOffline(false)).catch(() => { /* 아직 안 된다: 다음 차례에 */ });
    }, RETRY_MS);
    return () => clearInterval(timer);
  }, [offline, refreshAll]);

  // 처리 중인 문서가 있는 폴더만 몇 초마다 다시 묻는다. 모두 끝나면(ready/failed) 멈춘다.
  // 옮기는 중: 새 문서(옮겨 간 폴더)가 ready가 되면 워커가 옛 문서를 지운다. 옛 문서 카드에 표시하고,
  // 옛 문서가 있는 폴더도 함께 폴링해야 사라지는 게 보인다
  const movingTo: Record<string, string> = {};
  for (const docs of Object.values(docsByCompany)) {
    for (const d of docs) if (d.replaces && isWorking(d)) movingTo[d.replaces] = d.company;
  }
  const workingCompanies = Object.entries(docsByCompany)
    .filter(([, docs]) => docs.some((d) => isWorking(d) || movingTo[d.doc_id]))
    .map(([cid]) => cid).sort().join(",");
  useEffect(() => {
    if (!workingCompanies) return;
    const timer = setInterval(() => {
      for (const cid of workingCompanies.split(",")) {
        refreshDocs(cid).catch((e) => {
          if (e instanceof ApiError && e.status === 404) {
            // 폴더가 지워졌다 (워커가 마지막 문서를 지운 뒤 폴더까지): 서버가 꺼진 게 아니다
            setDocsByCompany((prev) => Object.fromEntries(Object.entries(prev).filter(([k]) => k !== cid)));
          } else {
            setOffline(true);
          }
        });
      }
      refreshCompanies().catch(() => setOffline(true));
    }, POLL_MS);
    return () => clearInterval(timer); // 폴링할 폴더가 바뀌거나 화면이 닫히면 멈춘다
  }, [workingCompanies, refreshDocs, refreshCompanies]);

  const selectCompany = (cid: string) => {
    setCompanyId(cid);
    try {
      localStorage.setItem(COMPANY_KEY, cid);
    } catch {
      /* 기억하지 못해도 괜찮다 */
    }
  };

  const saveSide = (w: number) => {
    try {
      localStorage.setItem(SIDE_KEY, String(w));
    } catch {
      /* 기억하지 못해도 괜찮다 */
    }
  };
  const toggleSide = () => {
    const next = sideW ? 0 : lastSideW.current;
    if (sideW) lastSideW.current = sideW;
    setSideW(next);
    saveSide(next);
  };

  // ---- 질문 ----
  const setAsk = (cid: string, change: Partial<AskState>) =>
    setAsks((prev) => ({ ...prev, [cid]: { ...(prev[cid] ?? EMPTY_ASK), ...change } }));

  const onAsk = async (question: string) => {
    if (!companyId) return;
    const cid = companyId; // 보낸 순간의 폴더. 답이 늦게 와도 이 폴더의 칸에 넣는다
    const seq = (askSeq.current[cid] ?? 0) + 1;
    askSeq.current[cid] = seq;
    setTab("ask");
    setAsk(cid, { loading: true, error: null });
    try {
      const result = await ask(question, cid);
      if (askSeq.current[cid] !== seq) return; // 같은 폴더에서 그 뒤에 또 물었다: 옛 답은 버린다
      // 첫 문장의 첫 출처를 바로 연다: 질문하자마자 근거가 보이게
      setAsk(cid, { answer: result, loading: false, savedAt: null,
                    selected: result.sentences.find((s) => s.citations.length)?.citations[0] ?? null });
      loadSaved(cid, false); // 방금 저장된 답이 기록 목록에 생긴다
      refreshMe();
    } catch (e) {
      if (askSeq.current[cid] === seq) setAsk(cid, { loading: false, error: e instanceof Error ? e.message : String(e) });
    }
  };

  // ---- 회사 비교: 진행 이벤트를 받는 대로 타임라인에 쌓고, 마지막에 답 하나 ----
  const onCompare = async (question: string, companyIds: string[]) => {
    compareAbort.current?.abort(); // 앞 질문이 아직 돌고 있으면 그만 받는다
    const controller = new AbortController();
    compareAbort.current = controller;
    setCompare((prev) => ({ ...EMPTY_COMPARE, saved: prev.saved, loading: true }));
    try {
      await streamCompare(question, companyIds, (e) => {
        if (controller.signal.aborted) return;
        if (e.type === "answer") {
          setCompare((prev) => ({ ...prev, answer: e.answer, selected: firstSource(e.answer), loading: false,
                                  savedAt: null }));
          loadCompareSaved(false);
          refreshMe();
        } else if (e.type === "error") {
          setCompare((prev) => ({ ...prev, error: e.message, loading: false }));
        } else {
          setCompare((prev) => ({ ...prev, events: [...prev.events, e] }));
        }
      }, controller.signal);
      // 이벤트 없이 연결이 끝났다 (서버 재시작 등)
      setCompare((prev) => (prev.loading ? { ...prev, loading: false, error: "The connection closed before an answer." } : prev));
    } catch (e) {
      if (controller.signal.aborted) return; // 사용자가 멈췄다
      setCompare((prev) => ({ ...prev, loading: false, error: e instanceof Error ? e.message : String(e) }));
    }
  };
  const stopCompare = () => {
    compareAbort.current?.abort();
    // 서버의 에이전트는 이번 단계를 마칠 때까지 돈다: 화면만 기다리기를 멈춘다
    setCompare((prev) => ({ ...prev, loading: false, error: "Stopped." }));
  };

  // ---- 답변 기록 (Phase 10-7): 새로고침해도 마지막 답이 남는다 ----
  // restore: 이 폴더에 보이는 답이 없으면, 문서가 바뀌지 않은 가장 최근 답을 다시 보여 준다 (LLM 없이)
  const loadSaved = useCallback((cid: string, restore: boolean) => {
    listAnswers("ask", cid).then(async (list) => {
      setAsks((prev) => ({ ...prev, [cid]: { ...(prev[cid] ?? EMPTY_ASK), saved: list } }));
      const latest = list.find((s) => !s.stale);
      if (!restore || !latest) return;
      const r = await getAnswer<AskResponse>(latest.id);
      if (!showable(r.response)) { console.warn("saved answer cannot be shown:", latest.id, r.response); return; }
      setAsks((prev) => {
        const cur = prev[cid] ?? EMPTY_ASK;
        if (cur.answer || cur.loading) return prev; // 그사이 사용자가 물었다
        return { ...prev, [cid]: { ...cur, answer: r.response, selected: firstSource(r.response), savedAt: r.created_at } };
      });
    }).catch(() => { /* 기록을 못 읽어도 질문은 된다 */ });
  }, []);

  useEffect(() => {
    if (companyId && !asks[companyId]?.saved) loadSaved(companyId, true);
  }, [companyId, asks, loadSaved]);

  // 기록 지우기: 지운 뒤 목록을 서버에서 다시 받는다. 지금 화면에 보이는 답은 그대로 둔다
  const removeSaved = (ids: number[], reload: () => void) => {
    Promise.all(ids.map((id) => deleteAnswer(id).catch(() => { /* 이미 없으면 그만 */ }))).finally(reload);
  };

  const openSaved = async (cid: string, id: number) => {
    try {
      const r = await getAnswer<AskResponse>(id);
      if (!showable(r.response)) throw new Error(`Saved answer ${id} cannot be shown. Ask the question again.`);
      setAsk(cid, { answer: r.response, selected: firstSource(r.response), savedAt: r.created_at, error: null });
    } catch (e) {
      setAsk(cid, { error: e instanceof Error ? e.message : String(e) });
    }
  };

  const loadCompareSaved = useCallback((restore: boolean) => {
    listAnswers("compare").then(async (list) => {
      setCompare((prev) => ({ ...prev, saved: list }));
      const latest = list.find((s) => !s.stale);
      if (!restore || !latest) return;
      const r = await getAnswer<CompareResponse>(latest.id);
      if (!showable(r.response)) { console.warn("saved comparison cannot be shown:", latest.id, r.response); return; }
      setCompare((prev) => (prev.answer || prev.loading ? prev
        : { ...prev, answer: r.response, selected: firstSource(r.response), savedAt: r.created_at }));
    }).catch(() => { /* 기록을 못 읽어도 비교는 된다 */ });
  }, []);

  useEffect(() => {
    loadCompareSaved(true);
  }, [loadCompareSaved]);

  const openCompareSaved = async (id: number) => {
    try {
      const r = await getAnswer<CompareResponse>(id);
      if (!showable(r.response)) throw new Error(`Saved comparison ${id} cannot be shown. Ask the question again.`);
      setCompare((prev) => ({ ...prev, answer: r.response, selected: firstSource(r.response), savedAt: r.created_at,
                              error: null, events: [] }));
    } catch (e) {
      setCompare((prev) => ({ ...prev, error: e instanceof Error ? e.message : String(e) }));
    }
  };

  const saveSplit = (pct: number) => {
    try {
      localStorage.setItem(SPLIT_KEY, String(pct));
    } catch {
      /* 기억하지 못해도 괜찮다 */
    }
  };
  const onPointerMove = (e: ReactPointerEvent) => {
    if (!dragging.current || !mainRef.current) return;
    const rect = mainRef.current.getBoundingClientRect();
    setLeftPct(clamp(((e.clientX - rect.left) / rect.width) * 100));
  };
  const onPointerUp = (e: ReactPointerEvent<HTMLDivElement>) => {
    dragging.current = false;
    e.currentTarget.releasePointerCapture(e.pointerId);
    saveSplit(leftPct);
  };

  const current = (companyId && asks[companyId]) || EMPTY_ASK;
  const askSource = current.answer && current.selected ? (current.answer.sources[current.selected] ?? null) : null;
  const dashSource = (companyId && dashSources[companyId]) || null;
  const compareSource = compare.answer && compare.selected ? (compare.answer.sources[compare.selected] ?? null) : null;
  const source = tab === "ask" ? askSource : tab === "compare" ? compareSource : dashSource;
  const docs = (companyId && docsByCompany[companyId]) || [];
  const companyName = companies.find((c) => c.company_id === companyId)?.name ?? "";

  return (
    <div className="app">
      <header className="top">
        <h1>Evidence-Based Financial Report Analyst</h1>
        <nav>
          <button type="button" className={tab === "dashboard" ? "active" : ""} onClick={() => setTab("dashboard")}>Dashboard</button>
          <button type="button" className={tab === "ask" ? "active" : ""} onClick={() => setTab("ask")}>Ask</button>
          <button type="button" className={tab === "compare" ? "active" : ""} onClick={() => setTab("compare")}>Compare</button>
        </nav>
        <div className="account">
          {questionsLeft !== null && (
            <span className={`quota${questionsLeft === 0 ? " empty" : ""}`}
                  title={`Free plan: ${q!.limit} questions a day (Ask and Compare together). Resets at midnight UTC.`}>
              {questionsLeft} question{questionsLeft === 1 ? "" : "s"} left today
            </span>
          )}
          <button type="button" className="account-name" title="Account settings" onClick={() => { refreshMe(); setSettingsOpen(true); }}>
            {user.name || user.email}
          </button>
          <button type="button" onClick={onSignOut}>Sign out</button>
        </div>
        {settingsOpen && <Settings user={user} onChanged={onUserChange} onClose={() => setSettingsOpen(false)} />}
      </header>
      {offline && <p className="offline">Cannot reach the API server. Retrying every few seconds…</p>}
      <div className="toasts" aria-live="polite">
        {toasts.map((t) => (
          // 누르면 그 폴더로 간다. 몇 초 뒤 저절로 사라진다
          <button key={t.id} type="button" className={`toast ${t.kind}`}
                  onClick={() => { selectCompany(t.companyId); setToasts((prev) => prev.filter((x) => x.id !== t.id)); }}>
            {t.kind === "ready" ? "✓ " : "✕ "}{t.text}
          </button>
        ))}
      </div>
      {/* 접으면 경계선 칸 자체를 뺀다. hidden으로 숨기면 그 칸이 비어서 main이 폭 0인 칸으로 밀려난다 */}
      <div className="body" style={{ gridTemplateColumns: sideW ? `${sideW}px 6px 1fr` : "28px 1fr" }}>
      <Folders companies={companies} companyId={companyId} docs={docs} collapsed={!sideW} onToggle={toggleSide}
               onSelect={selectCompany}
               onChanged={(cid) => { refreshDocs(cid).catch(() => {}); refreshCompanies().catch(() => {}); refreshMe(); }}
               onCreated={(c) => { setCompanies((prev) => [...prev, c]); selectCompany(c.company_id); }}
               onDeleted={() => { refreshCompanies().catch(() => {}); }} movingTo={movingTo} isAdmin={user.is_admin} />
      {sideW > 0 && <div
        className="divider side"
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize folders"
        tabIndex={0}
        onPointerDown={(e) => {
          draggingSide.current = true;
          e.currentTarget.setPointerCapture(e.pointerId);
        }}
        onPointerMove={(e) => {
          if (!draggingSide.current) return;
          const left = e.currentTarget.parentElement?.getBoundingClientRect().left ?? 0;
          setSideW(clampSide(e.clientX - left));
        }}
        onPointerUp={(e) => {
          draggingSide.current = false;
          e.currentTarget.releasePointerCapture(e.pointerId);
          saveSide(sideW);
        }}
        onKeyDown={(e) => {
          if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
          const next = clampSide(sideW + (e.key === "ArrowLeft" ? -10 : 10));
          setSideW(next);
          saveSide(next);
        }}
      />}
      <main ref={mainRef} style={{ gridTemplateColumns: `${leftPct}% 8px 1fr` }}>
        <div className="left">
          <div hidden={tab !== "dashboard"} className="panel">
            {companyId && (
              <Dashboard companyId={companyId} docs={docs}
                         onShow={(s) => setDashSources((prev) => ({ ...prev, [companyId]: s }))} onWhy={onAsk} />
            )}
          </div>
          <div hidden={tab !== "ask"} className="panel">
            <AnswerPanel key={companyId ?? "none"} companyId={companyId ?? ""} companyName={companyName} loading={current.loading}
                         error={current.error} answer={current.answer} selected={current.selected}
                         saved={current.saved ?? []} savedAt={current.savedAt}
                         onOpenSaved={(id) => companyId && openSaved(companyId, id)}
                         onDeleteSaved={(ids) => companyId && removeSaved(ids, () => loadSaved(companyId, false))}
                         onClearSaved={() => companyId && clearAnswers("ask", companyId)
                           .finally(() => loadSaved(companyId, false))}
                         onAsk={onAsk} onSelect={(id) => companyId && setAsk(companyId, { selected: id })} />
          </div>
          <div hidden={tab !== "compare"} className="panel">
            <ComparePanel companies={companies} state={compare} onAsk={onCompare} onStop={stopCompare}
                          onOpenSaved={openCompareSaved}
                          onDeleteSaved={(ids) => removeSaved(ids, () => loadCompareSaved(false))}
                          onClearSaved={() => clearAnswers("compare").finally(() => loadCompareSaved(false))}
                          onSelect={(id) => setCompare((prev) => ({ ...prev, selected: id }))} />
          </div>
        </div>
        <div
          className="divider"
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize panels"
          aria-valuenow={Math.round(leftPct)}
          tabIndex={0}
          onPointerDown={(e) => {
            dragging.current = true;
            e.currentTarget.setPointerCapture(e.pointerId); // 마우스가 선 밖으로 나가도 계속 끌린다
          }}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onKeyDown={(e) => {
            if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
            const next = clamp(leftPct + (e.key === "ArrowLeft" ? -2 : 2));
            setLeftPct(next);
            saveSplit(next);
          }}
        />
        <PdfViewer source={source} />
      </main>
      </div>
    </div>
  );
}