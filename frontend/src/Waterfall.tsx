// 순이익 워터폴을 SVG로 직접 그린다.
// 막대마다 서버가 계산한 start/end(누적 높이)를 그대로 쓴다. 이 컴포넌트는 "값 -> 화면 좌표"만 한다.
import type { Bar, Unit } from "./api";
import { formatMoney, unitName } from "./api";

const BASE_W = 720; // 막대가 적을 때의 viewBox 폭. 실제 화면 폭은 CSS(width: 100%)가 정한다
const MIN_SLOT = 64; // 막대 하나가 차지하는 최소 폭. 막대가 많으면(Valero 10개) 그림이 넓어지고 가로 스크롤이 생긴다
const PLOT_H = 206;
const CHAR_W = 6.2; // 11px 글자 하나의 대략적인 폭 (라벨 자리 계산용)
const ANGLE = 35; // 아래 라벨을 기울이는 각도
const MAX_CHARS = 22; // 이보다 긴 라벨은 줄이고, 전체 이름은 마우스를 올리면 보인다
const SCALE_FLOOR = 0.8; // 좁은 화면에서도 글자가 원래 크기의 80% 밑으로 작아지지 않게: 그 대신 스크롤
const COLORS = { total: "#888780", up: "#2a78d6", down: "#e34948" };

type Props = { bars: Bar[]; unit: Unit; selected: number | null; onSelect: (index: number) => void };

export function Waterfall({ bars, unit, selected, onSelect }: Props) {
  // 세로축 범위: 0부터 그리면 변화가 안 보인다. 가장 낮은 계단보다 조금 아래에서 자른다 (잘렸다고 표시한다)
  const lows = bars.flatMap((b) => (b.kind === "total" ? [b.end] : [b.start, b.end]));
  const highs = bars.flatMap((b) => [b.start, b.end]);
  const span = Math.max(...highs) - Math.min(...lows);
  const step = niceStep(span / 4);
  const yMin = Math.max(0, Math.floor((Math.min(...lows) - span * 0.25) / step) * step);
  const yMax = Math.ceil((Math.max(...highs) + span * 0.1) / step) * step;

  // 라벨 길이에 맞춰 여백을 정한다: 기울인 글자가 왼쪽과 아래로 얼마나 나가는지 계산해서 잘리지 않게
  const names = bars.map((b) => fit(displayName(b)));
  const longest = Math.max(...names.map((n) => n.length)) * CHAR_W;
  const rad = (ANGLE * Math.PI) / 180;
  const W = Math.max(BASE_W, 56 + 12 + bars.length * MIN_SLOT);
  const slot0 = (W - 68) / bars.length;
  const firstReach = names[0].length * CHAR_W * Math.cos(rad) - slot0 / 2; // 첫 라벨이 막대 중심에서 왼쪽으로 나가는 길이
  const PAD = { top: 24, right: 12, bottom: Math.ceil(longest * Math.sin(rad)) + 44, left: Math.max(56, Math.ceil(firstReach) + 8) };
  const H = PAD.top + PLOT_H + PAD.bottom;
  const plotW = W - PAD.left - PAD.right;
  const plotH = PLOT_H;
  const y = (v: number) => PAD.top + ((yMax - Math.max(v, yMin)) / (yMax - yMin)) * plotH;
  const slot = plotW / bars.length;
  const barW = Math.min(slot * 0.6, 48);

  const ticks: number[] = [];
  for (let t = yMin; t <= yMax; t += step) ticks.push(t);

  return (
    <div className="waterfall-scroll">
    <svg viewBox={`0 0 ${W} ${H}`} className="waterfall" role="img" style={{ minWidth: Math.round(W * SCALE_FLOOR) }}
         aria-label="Waterfall from prior-year to current-year net income, one bar per income statement driver">
      {ticks.map((t) => (
        <g key={t}>
          <line x1={PAD.left} x2={W - PAD.right} y1={y(t)} y2={y(t)} className="grid" />
          <text x={PAD.left - 6} y={y(t) + 4} className="tick" textAnchor="end">{formatMoney(t, unit)}</text>
        </g>
      ))}
      {yMin > 0 && (
        // 축이 0에서 시작하지 않는다는 표시: 처음과 끝 막대는 실제로 0부터 서 있다
        <text x={PAD.left} y={H - 8} className="axis-note">
          Axis starts at {formatMoney(yMin, unit)} (statement unit: {unitName(unit)}); total bars rise from 0.
        </text>
      )}

      {bars.map((b, i) => {
        const x = PAD.left + i * slot + (slot - barW) / 2;
        const top = b.kind === "total" ? y(b.end) : y(Math.max(b.start, b.end));
        const bottom = b.kind === "total" ? y(yMin) : y(Math.min(b.start, b.end));
        const label = b.kind === "total" ? formatMoney(b.value, unit) : `${b.value > 0 ? "+" : ""}${formatMoney(b.value, unit)}`;
        const next = bars[i + 1];
        return (
          <g key={i} className={`bar${selected === i ? " selected" : ""}`} onClick={() => onSelect(i)}>
            <title>{`${b.label}: ${label}`}</title>
            <rect x={x} y={top} width={barW} height={Math.max(bottom - top, 1)} rx={3} fill={COLORS[b.kind]} />
            <text x={x + barW / 2} y={top - 6} className="value" textAnchor="middle">{label}</text>
            <text x={x + barW / 2} y={H - PAD.bottom + 14} className="tick"
                  textAnchor="end" transform={`rotate(-${ANGLE} ${x + barW / 2} ${H - PAD.bottom + 14})`}>
              {names[i]}
            </text>
            {next && next.kind !== "total" && (
              // 계단을 잇는 선: 이 막대가 끝난 높이 = 다음 막대가 시작하는 높이
              <line x1={x + barW} x2={x + slot} y1={y(b.end)} y2={y(b.end)} className="connector" />
            )}
          </g>
        );
      })}
    </svg>
    </div>
  );
}

// 키(item)로 짧은 이름을 정한다. 회사마다 원문 라벨이 달라도(Valero 'Net income (loss) attributable to
// noncontrolling interests') 같은 항목은 같은 이름이 된다. 원문 전체는 막대에 마우스를 올리면 보인다
const SHORT: Record<string, string> = {
  net_revenue: "Revenue",
  cost_of_products_sold: "Cost of sales",
  gross_profit: "Gross profit",
  rd_e: "R&D",
  marketing_selling: "Marketing",
  general_admin: "G&A",
  sg_a: "SG&A",
  restructuring: "Restructuring",
  impairment: "Impairment",
  depreciation_amortization: "D&A",
  other_operating_expenses: "Other opex",
  interest_expense: "Interest",
  other_income_net: "Other income",
  tax_provision: "Income taxes",
  noncontrolling_interests: "Noncontrolling int.",
};

function displayName(b: Bar): string {
  if (b.kind === "total") return b.label; // 'FY2024 net income'
  return SHORT[b.item] ?? short(b.label);
}

function fit(name: string): string {
  return name.length <= MAX_CHARS ? name : `${name.slice(0, MAX_CHARS - 1)}…`;
}

function niceStep(raw: number): number {
  const p = 10 ** Math.floor(Math.log10(raw));
  return [1, 2, 5, 10].map((m) => m * p).find((s) => s >= raw) ?? 10 * p;
}

function short(label: string): string {
  return label
    .replace("Provision for income taxes", "Income taxes")
    .replace("Interest and other income (expense), net", "Other income")
    .replace("Research, development and engineering", "RD&E")
    .replace("General and administrative", "G&A")
    .replace("Marketing and selling", "Marketing")
    .replace("Selling, general, and administrative", "SG&A")
    .replace("Income tax expense", "Income taxes")
    .replace("Other income (expense), net", "Other income")
    .replace("Restructuring charges, net - operating expenses", "Restructuring");
}