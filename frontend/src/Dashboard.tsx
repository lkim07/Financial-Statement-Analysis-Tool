// 대시보드: 질문하지 않아도 보이는 것. 핵심 지표 카드와 순이익 워터폴.
// 카드나 막대를 누르면 오른쪽 PDF에서 그 숫자가 있는 손익계산서 행을 칠한다.
//
// 문서를 바꿔도 고른 항목은 유지한다: FY2025의 "Income taxes"를 보다가 FY2024로 바꾸면
// FY2024의 같은 막대가 선택되고 그 행이 칠해진다 (같은 항목을 두 해에 걸쳐 비교).
// 받아 온 요약은 문서(와 처리 시각)마다 저장해 두고 다시 부르지 않는다.
//
// Phase 9: 고른 폴더의 문서만 보인다. 문서 목록은 부모(App)가 폴링해서 내려 준다.
// 금액은 서버가 준 단위(AMAT 백만, Lam 천 달러)를 보고 $7.0B처럼 표시한다.
import { useEffect, useState } from "react";
import type { Bar, Doc, Source, Summary } from "./api";
import { docLabel, formatMoney, formatValue, getSummary, unitName } from "./api";
import { Waterfall } from "./Waterfall";

type Props = {
  companyId: string;
  docs: Doc[];
  onShow: (source: Source) => void;
  onWhy: (question: string) => void;
};

/** 다시 처리된 문서는 숫자가 바뀌었을 수 있다: 처리 시각까지 열쇠에 넣는다 */
const cacheKey = (d: Doc) => `${d.doc_id}@${d.updated_at}`;

/** 막대를 문서와 상관없이 가리키는 열쇠. 처음/끝 순이익은 item이 같아서 위치로 구분한다. */
function barKey(bar: Bar, index: number, bars: Bar[]): string {
  if (bar.kind !== "total") return bar.item;
  return index === 0 ? "start" : index === bars.length - 1 ? "end" : bar.item;
}

export function Dashboard({ companyId, docs, onShow, onWhy }: Props) {
  const [docIds, setDocIds] = useState<Record<string, string>>({}); // 폴더마다 고른 문서
  const [summaries, setSummaries] = useState<Record<string, Summary>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [selectedKey, setSelectedKey] = useState<string | null>(null);

  // 대시보드는 재무제표가 있는 10-K, 처리가 끝난 것만. 최신 리포트부터
  const reports = docs.filter((d) => d.doc_type === "10-K" && d.status === "ready")
    .sort((a, b) => (b.fiscal_year ?? 0) - (a.fiscal_year ?? 0));
  const doc = reports.find((d) => d.doc_id === docIds[companyId]) ?? reports[0];
  const docId = doc?.doc_id ?? null;
  const key = doc ? cacheKey(doc) : null;

  /** 이 요약에서 고른 항목의 막대를 PDF에 보여 준다. 이벤트와 응답 처리에서만 부른다
      (렌더링 중에 부모의 상태를 바꾸면 React가 경고한다). */
  const showSelected = (s: Summary, key: string | null) => {
    const bars = s.waterfall.bars;
    const bar = bars.find((b, i) => barKey(b, i, bars) === key);
    if (bar) onShow(bar.source);
  };

  useEffect(() => {
    if (!docId || !key || summaries[key] || errors[key]) return; // 이미 받아 둔 문서는 다시 부르지 않는다
    let cancelled = false; // 문서를 빨리 바꾸면 늦게 온 옛 응답이 새 화면을 덮지 않게
    getSummary(docId)
      .then((s) => {
        if (cancelled) return;
        setSummaries((prev) => ({ ...prev, [key]: s }));
        showSelected(s, selectedKey); // 처음 받는 문서도 고른 항목을 바로 보여 준다
      })
      .catch((e) => !cancelled && setErrors((prev) => ({ ...prev, [key]: e instanceof Error ? e.message : String(e) })));
    return () => {
      cancelled = true;
    };
    // showSelected/selectedKey가 바뀔 때마다 다시 부르면 안 된다: 문서가 바뀔 때만 받아 온다
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docId, key, summaries, errors]);

  const summary = key ? summaries[key] : undefined;
  const bars = summary?.waterfall.bars ?? [];
  const selectedIndex = bars.findIndex((b, i) => barKey(b, i, bars) === selectedKey);
  const bar = selectedIndex >= 0 ? bars[selectedIndex] : null;

  if (!doc) {
    return <section className="dashboard"><p className="hint">
      {docs.some((d) => d.status !== "ready" && d.status !== "failed")
        ? "A report is still being processed. The dashboard appears when it is ready."
        : "No processed 10-K in this folder yet. Upload one on the left."}
    </p></section>;
  }
  const error = key ? errors[key] : undefined;
  /** 문서를 바꾼다. 고른 항목(selectedKey)은 그대로라서 같은 항목의 다른 해 행이 칠해진다 */
  const selectDoc = (id: string) => {
    setDocIds((prev) => ({ ...prev, [companyId]: id }));
    const next = reports.find((d) => d.doc_id === id);
    const cached = next && summaries[cacheKey(next)];
    if (cached) showSelected(cached, selectedKey); // 받아 둔 문서면 같은 항목을 바로 보여 준다
  };
  const picker = (
    <select value={docId ?? ""} onChange={(e) => selectDoc(e.target.value)}>
      {reports.map((d) => <option key={d.doc_id} value={d.doc_id}>{docLabel(d)}</option>)}
    </select>
  );
  if (error) {
    // 숫자 검사를 통과하지 못한 문서: 숫자를 저장하지 않았다 (decision 034). 질문은 된다
    return <section className="dashboard"><div className="dash-head">{picker}</div>
      <p className="warn">⚠ No dashboard for this report: {doc.warning ?? error}</p>
      <p className="hint">You can still ask questions about it in the Ask tab.</p></section>;
  }
  if (!summary) return <section className="dashboard"><p className="hint">Loading the financial statements…</p></section>;

  const wf = summary.waterfall;
  const money = (v: number) => formatMoney(v, wf.unit);

  return (
    <section className="dashboard">
      <div className="dash-head">
        {picker}
        <span className="hint">Fiscal {wf.prior_year} → {wf.year}. Numbers come from the statements, computed by code.</span>
        {doc.warning && <p className="warn">⚠ {doc.warning}</p>}
      </div>

      <div className="kpis">
        {summary.kpis.map((k) => (
          <button key={k.item} type="button" className="kpi" onClick={() => onShow(k.source)}>
            <span className="kpi-name">{k.name}{k.computed && " (calculated)"}</span>
            <span className="kpi-value">{formatValue(k.current, k.kind, k.unit)}</span>
            <span className={`kpi-change ${k.change >= 0 ? "up" : "down"}`}>
              {k.kind === "pct"
                ? `${k.change >= 0 ? "+" : ""}${k.change.toFixed(1)} pts`
                : `${k.change >= 0 ? "+" : ""}${formatValue(k.change, k.kind, k.unit)}${k.change_pct != null ? ` (${k.change_pct >= 0 ? "+" : ""}${k.change_pct}%)` : ""}`}
            </span>
          </button>
        ))}
      </div>

      <h2>Why net income changed: {wf.change >= 0 ? "+" : ""}{money(wf.change)}</h2>
      <Waterfall bars={bars} unit={wf.unit} selected={selectedIndex >= 0 ? selectedIndex : null}
                 onSelect={(i) => {
                   setSelectedKey(barKey(bars[i], i, bars));
                   onShow(bars[i].source);
                 }} />
      <p className="legend">
        <span className="sw total" /> net income <span className="sw up" /> raised net income <span className="sw down" /> lowered net income
      </p>

      {bar && (
        <div className="bar-detail">
          <strong>{bar.label}</strong>{" "}
          {bar.kind === "total"
            ? money(bar.value)
            : `${bar.value > 0 ? "+" : ""}${money(bar.value)} to net income`}
          <span className="hint"> (statement: {Math.abs(bar.kind === "total" ? bar.value : bar.value).toLocaleString()} {unitName(wf.unit)})</span>
          {bar.question && <button type="button" onClick={() => onWhy(bar.question!)}>Why? Ask the reports ↗</button>}
          {reports.filter((d) => d.doc_id !== docId).map((d) => (
            // 같은 항목을 다른 해 보고서에서: 문서만 바꾸고 고른 항목은 그대로 둔다
            <button key={d.doc_id} type="button" onClick={() => selectDoc(d.doc_id)}>Compare with {docLabel(d)} →</button>
          ))}
        </div>
      )}
      {selectedKey && selectedIndex < 0 && (
        <p className="hint">This item did not change net income in {summary.label}, so it has no bar here.</p>
      )}
    </section>
  );
}