// 회사 비교 (Phase 10-5): 회사 고르기, 질문, 실시간 진행 타임라인, 검사를 마친 답.
// 회사는 체크박스가 기준이다: 에이전트는 체크된 회사만 볼 수 있다 (도구의 회사 목록이 그것뿐이다).
// 질문을 쓰면 이름과 티커로 회사를 찾아 자동으로 체크한다. 사용자가 끄면 다시 켜지 않는다.
import { useState } from "react";
import type { AgentEvent, Company, CompareResponse, SavedAnswer, Source } from "./api";
import { detectCompanies, sameQuestion, whenText } from "./api";

const MAX = 5;
const EXAMPLES = [
  "Which company is more profitable on operating and net margin?",
  "Compare free cash flow margins and shareholder returns.",
  "Why did each company's net income change in the latest fiscal year?",
];

const STATUS_TEXT = { answered: "Answered", partial: "Partly answered", no_evidence: "No evidence found" } as const;

export type CompareState = {
  answer: CompareResponse | null;
  selected: string | null;
  loading: boolean;
  error: string | null;
  events: AgentEvent[];
  saved: SavedAnswer[]; // 비교 답변 기록 (서버, 최근 것부터)
  savedAt: string | null; // 지금 보이는 답이 저장된 답이면 그 시각
};

type Props = {
  companies: Company[];
  state: CompareState;
  onAsk: (question: string, companyIds: string[]) => void;
  onStop: () => void;
  onSelect: (sourceId: string) => void;
  onOpenSaved: (id: number) => void;
  onDeleteSaved: (ids: number[]) => void; // 기록에서 지우기
  onClearSaved: () => void; // 비교 기록 모두 지우기
};

/** 타임라인 한 줄: 도구 이름 대신 사람이 읽는 말로 */
function describe(tool: string, args: Record<string, unknown>, names: Record<string, string>): string {
  const name = (id: unknown) => names[String(id)] ?? String(id);
  switch (tool) {
    case "list_companies": return "Checking which companies are available";
    case "get_metrics": return `Reading ${name(args.company_id)}'s metrics`;
    case "compare_metrics": return `Comparing ${((args.company_ids as string[]) ?? []).map(name).join(", ")}`;
    case "explain_change": return `Breaking down ${name(args.company_id)}'s net income change`;
    case "search_filing": return `Searching ${name(args.company_id)}'s filings: “${String(args.query ?? "")}”`;
    default: return tool;
  }
}

type Line = { key: string; text: string; state: "running" | "done" | "error" | "repeated"; ms?: number };

function timeline(events: AgentEvent[], names: Record<string, string>, loading: boolean): Line[] {
  const lines: Line[] = [];
  for (const e of events) {
    if (e.type === "tool_started") {
      lines.push({ key: `${lines.length}`, text: describe(e.tool, e.arguments, names), state: "running" });
    } else if (e.type === "tool_done") {
      // 같은 단계에 도구 여러 개를 같이 부를 수 있다: 아직 끝나지 않은 같은 도구 줄 중 첫 번째
      const line = lines.find((l) => l.state === "running" && l.text === describe(e.tool, e.arguments, names));
      if (line) Object.assign(line, { state: e.error ? "error" : e.repeated ? "repeated" : "done", ms: e.ms });
    }
  }
  const last = events[events.length - 1];
  if (loading && last && (last.type === "thinking" || last.type === "start")) {
    const stopped = last.type === "thinking" && last.stopped;
    lines.push({ key: "thinking", text: stopped ? `Writing the answer (${stopped})` : lines.length ? "Reading the results…" : "Planning…", state: "running" });
  }
  return lines;
}

const MARK = { running: "…", done: "✓", error: "✕", repeated: "↺" } as const;

function chipText(s: Source): string {
  return s.kind === "registry" ? "Companies in this app" : s.label;
}

export function ComparePanel({ companies, state, onAsk, onStop, onSelect, onOpenSaved, onDeleteSaved, onClearSaved }: Props) {
  const [confirmClear, setConfirmClear] = useState(false);
  const [question, setQuestion] = useState("");
  const [repeat, setRepeat] = useState<SavedAnswer | null>(null);
  const [manualOn, setManualOn] = useState<string[]>([]);
  const [manualOff, setManualOff] = useState<string[]>([]);

  const ready = companies.filter((c) => (c.documents.ready ?? 0) > 0 && !c.deleting);
  const names = Object.fromEntries(companies.map((c) => [c.company_id, c.name]));
  const auto = detectCompanies(question, ready);
  const suggestion = EXAMPLES[0];

  // 글이 바뀌면: 질문에서 사라진 회사는 '사용자가 끔' 기억도 지운다.
  // 그래야 잘라 냈다가(Ctrl+X) 다시 붙이거나 다시 쓰면 그 회사가 다시 자동으로 체크된다
  const changeQuestion = (text: string) => {
    setQuestion(text);
    const found = detectCompanies(text, ready);
    setManualOff((v) => v.filter((id) => found.includes(id)));
  };
  const checked = ready.map((c) => c.company_id)
    .filter((id) => (auto.includes(id) && !manualOff.includes(id)) || manualOn.includes(id));

  const toggle = (id: string) => {
    if (checked.includes(id)) {
      setManualOn((v) => v.filter((x) => x !== id));
      if (auto.includes(id)) setManualOff((v) => [...v, id]);
    } else {
      setManualOff((v) => v.filter((x) => x !== id));
      if (!auto.includes(id)) setManualOn((v) => [...v, id]);
    }
  };

  const tooMany = checked.length > MAX;
  const canAsk = !state.loading && question.trim().length >= 3 && checked.length > 0 && !tooMany;
  const sameSet = (a: string[], b: string[]) => a.length === b.length && a.every((x) => b.includes(x));
  const submit = (force = false) => {
    if (!canAsk) return;
    setRepeat(null);
    // 같은 질문, 같은 회사들: 저장된 답을 볼지 새로 물을지 고르게 한다
    const same = state.saved.find((s) => !s.stale && sameQuestion(s.question, question) && sameSet(s.company_ids, checked));
    if (same && !force) {
      setRepeat(same);
      return;
    }
    onAsk(question.trim(), checked);
  };
  const recent = state.saved.slice(0, 6);
  const lines = timeline(state.events, names, state.loading);
  const a = state.answer;

  return (
    <section className="answer-panel compare">
      <fieldset className="pick">
        <legend className="hint">Companies to compare (up to {MAX})</legend>
        {ready.length === 0 && <p className="hint">No company has a processed report yet. Upload a 10-K first.</p>}
        {ready.map((c) => (
          <label key={c.company_id} className={checked.includes(c.company_id) ? "on" : ""}>
            <input type="checkbox" checked={checked.includes(c.company_id)} onChange={() => toggle(c.company_id)} />
            {c.name}{c.ticker ? ` (${c.ticker})` : ""}
            {auto.includes(c.company_id) && !manualOff.includes(c.company_id) && (
              <span className="auto" title="Found in your question">auto</span>
            )}
          </label>
        ))}
        {tooMany && <p className="error">Pick at most {MAX} companies.</p>}
      </fieldset>

      <form onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <textarea value={question} onChange={(e) => changeQuestion(e.target.value)} rows={3}
                  placeholder={suggestion}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); submit(); }
                    // 빈 칸에서 Tab이나 →: 회색 예시 문장을 그대로 쓴다 (비어 있지 않으면 원래대로 동작)
                    if (!question && (e.key === "Tab" || e.key === "ArrowRight")) {
                      e.preventDefault();
                      changeQuestion(suggestion);
                    }
                  }} />
        {state.loading
          ? <button type="button" onClick={onStop}>Stop</button>
          : <button type="submit" disabled={!canAsk} title="Ctrl+Enter">Compare</button>}
      </form>
      {!question && <p className="hint">Press Tab or → to use the grey example.</p>}
      {repeat && (
        <div className="repeat">
          You compared these on {whenText(repeat.created_at)}.
          <button type="button" onClick={() => { onOpenSaved(repeat.id); setRepeat(null); }}>Show saved answer</button>
          <button type="button" onClick={() => submit(true)}>Ask again</button>
        </div>
      )}
      {recent.length > 0 && (
        <div className="examples recent">
          <span className="hint recent-head">
            Recent
            {confirmClear ? (
              <>
                {" "}· Clear all?{" "}
                <button type="button" className="link small danger" onClick={() => { onClearSaved(); setConfirmClear(false); }}>
                  Yes
                </button>{" "}
                <button type="button" className="link small" onClick={() => setConfirmClear(false)}>No</button>
              </>
            ) : (
              <button type="button" className="link small" disabled={state.loading} onClick={() => setConfirmClear(true)}>Clear</button>
            )}
          </span>
          {recent.map((s) => (
            <div key={s.id} className="recent-item">
              <button type="button" disabled={state.loading} className={s.stale ? "stale" : ""}
                      title={s.stale ? "Documents changed since this answer: click to ask again"
                        : `Saved ${whenText(s.created_at)}: click to show it`}
                      onClick={() => (s.stale ? onAsk(s.question, s.company_ids) : onOpenSaved(s.id))}>
                {s.question} <span className="hint">· {s.company_ids.map((id) => names[id] ?? id).join(", ")}</span>
                {s.stale ? " ↻" : ""}
              </button>
              <button type="button" className="remove" disabled={state.loading} title="Remove from history"
                      aria-label={`Remove "${s.question}" from history`} onClick={() => onDeleteSaved([s.id])}>
                ×
              </button>
            </div>
          ))}
        </div>
      )}
      <div className="examples">
        {EXAMPLES.map((q) => (
          <button key={q} type="button" onClick={() => changeQuestion(q)} disabled={state.loading}>{q}</button>
        ))}
      </div>

      {lines.length > 0 && (state.loading || !a) && (
        <ol className="timeline" aria-live="polite">
          {lines.map((l) => (
            <li key={l.key} className={l.state}>
              <span className="mark">{MARK[l.state]}</span> {l.text}
              {l.ms !== undefined && <span className="ms">{l.ms} ms</span>}
            </li>
          ))}
        </ol>
      )}
      {state.error && <p className="error">{state.error}</p>}

      {a && !state.loading && (
        <div className="answer">
          <p className="asked">Q: {a.question} · {a.company_ids.map((id) => names[id] ?? id).join(", ")}
            {state.savedAt && <span className="saved-at"> · saved {whenText(state.savedAt)}</span>}</p>
          <p className={`status status-${a.status}`}>{STATUS_TEXT[a.status]}</p>

          {a.notes.map((n) => (
            <p key={n} className="system-note" title="Added by a code check, not by the AI">⚠ System check: {n}</p>
          ))}
          {a.unavailable.length > 0 && (
            <div className="unavailable">
              <span className="hint">Not in this app:</span>
              {a.unavailable.map((u) => <span key={u} className="na-chip">{u}</span>)}
              <span className="hint">Create a folder and upload its 10-K to include it.</span>
            </div>
          )}

          <ol>
            {a.sentences.map((s, i) => {
              const firstPdf = s.citations.find((c) => a.sources[c] && a.sources[c].kind !== "registry");
              return (
                <li key={i} className={s.inferred ? "sentence inferred" : "sentence"}
                    onClick={() => firstPdf && onSelect(firstPdf)}>
                  <span>{s.text}</span>
                  {s.inferred && (
                    <span className="calc" title="Calculated or inferred by the AI from the numbers above, not stated in the report">
                      calculated
                    </span>
                  )}
                  <div className="chips">
                    {s.citations.map((cid) => {
                      const src = a.sources[cid];
                      if (!src) return null;
                      const pdf = src.kind !== "registry";
                      return (
                        <button key={cid} type="button" disabled={!pdf}
                                className={`chip chip-${src.kind}${cid === state.selected ? " active" : ""}`}
                                onClick={(e) => { e.stopPropagation(); if (pdf) onSelect(cid); }}>
                          {chipText(src)}
                        </button>
                      );
                    })}
                  </div>
                </li>
              );
            })}
          </ol>
          {a.missing && <p className="missing">Missing: {a.missing}</p>}
          {a.problems.length > 0 && (
            <details className="problems">
              <summary>Some statements could not be verified ({a.problems.length})</summary>
              <ul>{a.problems.map((p) => <li key={p}>{p}</li>)}</ul>
            </details>
          )}
          <details className="how">
            <summary>How this answer was made ({a.trace.length} tool call{a.trace.length === 1 ? "" : "s"})</summary>
            <ol>
              {a.trace.map((t, i) => (
                <li key={i}>
                  {describe(t.tool, t.arguments, names)} <span className="ms">{t.ms} ms</span>
                  {t.repeated && <span className="hint"> (repeated, not run again)</span>}
                  {t.error && <span className="error"> {t.error}</span>}
                </li>
              ))}
            </ol>
          </details>
        </div>
      )}
    </section>
  );
}