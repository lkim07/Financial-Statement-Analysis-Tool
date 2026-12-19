// 왼쪽: 질문 입력, 예시 질문, 답변 문장과 출처 칩.
import { useState } from "react";
import type { AskResponse, SavedAnswer, Source } from "./api";
import { sameQuestion, sendFeedback, whenText } from "./api";

// 어느 회사 폴더에서나 통하는 질문 (회사 이름을 넣지 않는다: 질문은 고른 폴더로 간다)
const EXAMPLES = [
  "Why did net income change in the latest fiscal year?",
  "Why did diluted EPS change more than net income?",
  "How much was spent on share repurchases and dividends?",
];

const RECENT_MAX = 6;

/** 복사용 글: 문장마다 출처 라벨을 붙인다. 메모나 이메일에 붙여도 근거가 따라간다 */
function answerAsText(answer: AskResponse): string {
  const lines = answer.sentences.map((s, i) => {
    const refs = s.citations.map((c) => answer.sources[c]).filter(Boolean)
      .map((src) => (src.kind === "computed" ? `calculated: ${src.heading}` : src.label));
    return `${i + 1}. ${s.text}${s.inferred ? " (inferred)" : ""}${refs.length ? ` [${refs.join("; ")}]` : ""}`;
  });
  return [`Q: ${answer.question}`, ...lines, answer.missing ? `Not found: ${answer.missing}` : ""]
    .filter(Boolean).join("\n");
}

const STATUS_TEXT = {
  answered: "Answered",
  partial: "Partly answered",
  no_evidence: "No evidence found",
} as const;

type Props = {
  companyId: string;
  companyName: string;
  loading: boolean;
  error: string | null;
  answer: AskResponse | null;
  selected: string | null;
  saved: SavedAnswer[]; // 이 폴더의 답변 기록 (서버, 최근 것부터)
  savedAt: string | null; // 지금 보이는 답이 저장된 답이면 그 시각
  onAsk: (question: string) => void;
  onOpenSaved: (id: number) => void; // 저장된 답 보기: LLM을 부르지 않는다
  onDeleteSaved: (ids: number[]) => void; // 기록에서 지우기 (같은 질문의 기록 모두)
  onClearSaved: () => void; // 이 폴더의 기록 모두 지우기
  onSelect: (sourceId: string) => void;
};

function chipText(source: Source): string {
  return source.kind === "computed" ? `Calculated: ${source.heading}` : source.label;
}

export function AnswerPanel({ companyName, loading, error, answer, selected, saved, savedAt, onAsk, onOpenSaved,
                             onDeleteSaved, onClearSaved, onSelect }: Props) {
  const [confirmClear, setConfirmClear] = useState(false);
  const [question, setQuestion] = useState(answer?.question ?? "");
  const [copied, setCopied] = useState(false);
  // 같은 질문을 또 보냈다: 저장된 답(무료, 바로)과 새로 묻기(문서를 다시 읽는다) 중 고르게 한다
  const [repeat, setRepeat] = useState<SavedAnswer | null>(null);

  const copy = async () => {
    if (!answer) return;
    try {
      await navigator.clipboard.writeText(answerAsText(answer));
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false); // 클립보드 권한이 없는 환경
    }
  };
  const [reporting, setReporting] = useState(false);
  const [report, setReport] = useState("");
  const [reported, setReported] = useState<string | null>(null);

  const submitReport = async () => {
    if (!answer) return;
    try {
      // 무엇이 틀렸는지와 그때의 답변을 같이 저장한다: 나중에 골든 질문이나 규칙 수정의 재료 (decision 034)
      const firstDoc = Object.values(answer.sources).find((s) => s.kind === "chunk")?.doc_id ?? null;
      await sendFeedback("answer", report.trim(), firstDoc, {
        company: companyName, question: answer.question, status: answer.status, answer_id: answer.answer_id ?? null,
        sentences: answer.sentences.map((s) => ({ text: s.text, citations: s.citations })),
      });
      setReported("Thanks, the report was saved.");
      setReporting(false);
      setReport("");
    } catch (e) {
      setReported(`Could not save the report: ${e instanceof Error ? e.message : String(e)}`);
    }
  };

  const submit = (q: string, force = false) => {
    setQuestion(q);
    setRepeat(null);
    if (q.trim().length < 3) return;
    const same = saved.find((s) => !s.stale && sameQuestion(s.question, q));
    if (same && !force) {
      setRepeat(same);
      return;
    }
    onAsk(q.trim());
  };

  // 최근 질문: 같은 질문은 가장 최근 것 하나만
  const recent = saved.filter((s, i) => saved.findIndex((t) => sameQuestion(t.question, s.question)) === i)
    .slice(0, RECENT_MAX);

  return (
    <section className="answer-panel">
      <form
        onSubmit={(e) => {
          e.preventDefault();
          submit(question);
        }}
      >
        <label className="hint">Questions go to the <strong>{companyName}</strong> folder only.</label>
        <textarea value={question} onChange={(e) => setQuestion(e.target.value)} rows={3}
                  placeholder={EXAMPLES[0]}
                  onKeyDown={(e) => {
                    // Ctrl+Enter(맥은 Cmd+Enter)로 보낸다. Enter만 누르면 줄바꿈
                    if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !loading) {
                      e.preventDefault();
                      submit(question);
                    }
                    // 빈 칸에서 Tab이나 →: 회색 예시 문장을 그대로 쓴다
                    if (!question && (e.key === "Tab" || e.key === "ArrowRight")) {
                      e.preventDefault();
                      setQuestion(EXAMPLES[0]);
                    }
                  }} />
        <button type="submit" disabled={loading} title="Ctrl+Enter">
          {loading ? "Thinking…" : "Ask"}
        </button>
      </form>

      {repeat && (
        <div className="repeat">
          You asked this on {whenText(repeat.created_at)}.
          <button type="button" onClick={() => { onOpenSaved(repeat.id); setRepeat(null); }}>Show saved answer</button>
          <button type="button" onClick={() => submit(question, true)}>Ask again</button>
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
              <button type="button" className="link small" disabled={loading} onClick={() => setConfirmClear(true)}>Clear</button>
            )}
          </span>
          {recent.map((s) => (
            // 저장된 답은 바로 연다. 그 뒤 문서가 바뀐 답은 보여 주지 않고 다시 묻는다
            <div key={s.id} className="recent-item">
              <button type="button" disabled={loading} className={s.stale ? "stale" : ""}
                      title={s.stale ? "Documents changed since this answer: click to ask again"
                        : `Saved ${whenText(s.created_at)}: click to show it`}
                      onClick={() => (s.stale ? submit(s.question, true) : onOpenSaved(s.id))}>
                {s.question}{s.stale ? " ↻" : ""}
              </button>
              <button type="button" className="remove" disabled={loading} title="Remove from history"
                      aria-label={`Remove "${s.question}" from history`}
                      onClick={() => onDeleteSaved(saved.filter((t) => sameQuestion(t.question, s.question)).map((t) => t.id))}>
                ×
              </button>
            </div>
          ))}
        </div>
      )}
      <div className="examples">
        {EXAMPLES.filter((q) => !recent.some((s) => sameQuestion(s.question, q))).map((q) => (
          <button key={q} type="button" onClick={() => submit(q)} disabled={loading}>
            {q}
          </button>
        ))}
      </div>

      {loading && <p className="hint">Routing, searching the reports and checking every citation…</p>}
      {error && <p className="error">{error}</p>}

      {answer && !loading && (
        <div className="answer">
          <div className="answer-head">
            <p className="asked">Q: {answer.question}{savedAt && <span className="saved-at"> · saved {whenText(savedAt)}</span>}</p>
            <button type="button" className="link small" onClick={copy}>{copied ? "Copied ✓" : "Copy answer"}</button>
          </div>
          <p className={`status status-${answer.status}`}>{STATUS_TEXT[answer.status]}</p>
          <ol>
            {answer.sentences.map((s, i) => (
              <li
                key={i}
                className={s.inferred ? "sentence inferred" : "sentence"}
                // 문장을 누르면 그 문장의 첫 출처를 연다
                onClick={() => s.citations[0] && onSelect(s.citations[0])}
              >
                <span>{s.text}</span>
                {s.inferred && <span className="tag">inferred</span>}
                <div className="chips">
                  {s.citations.map((cid) => {
                    const src = answer.sources[cid];
                    if (!src) return null;
                    return (
                      <button
                        key={cid}
                        type="button"
                        className={`chip chip-${src.kind}${cid === selected ? " active" : ""}`}
                        onClick={(e) => {
                          e.stopPropagation(); // 문장 클릭과 겹치지 않게
                          onSelect(cid);
                        }}
                      >
                        {chipText(src)}
                      </button>
                    );
                  })}
                </div>
              </li>
            ))}
          </ol>
          {answer.missing && <p className="missing">Not found in the retrieved sections: {answer.missing}</p>}
          {answer.route.decomposed && (
            <p className="hint">Explained with a bridge: {answer.route.drivers.join(", ")}</p>
          )}
          {answer.problems.length > 0 && <p className="error">Checks: {answer.problems.join("; ")}</p>}
          {reporting ? (
            <form className="report" onSubmit={(e) => { e.preventDefault(); submitReport(); }}>
              <textarea rows={2} value={report} onChange={(e) => setReport(e.target.value)} required minLength={3}
                        placeholder="What is wrong? e.g. the total is the SCT total, not Total Direct Compensation" />
              <div className="row">
                <button type="submit">Send report</button>
                <button type="button" onClick={() => setReporting(false)}>Cancel</button>
              </div>
            </form>
          ) : (
            <button type="button" className="link small" onClick={() => { setReporting(true); setReported(null); }}>
              Something wrong? Report it
            </button>
          )}
          {reported && <p className="hint">{reported}</p>}
        </div>
      )}
    </section>
  );
}