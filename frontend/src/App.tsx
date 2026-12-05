import { useEffect, useState, type FormEvent } from 'react';
import { ask, getCatalog } from './api';
import type { Analysis, Catalog, Evidence, Turn } from './types';

const statuses = {
  complete: 'Answer',
  partial: 'Partial answer',
  clarification: 'Clarification needed',
  empty: 'No matching rows',
  unsupported: 'Outside scope',
};

const agentLabels: Record<string, string> = {
  planner: 'Planner',
  sql: 'SQL',
  python: 'Python',
  reviewer: 'Reviewer',
};

const NUM_RE = /^-?\d+(\.\d+)?$/;
const DELTA_COL_RE = /\b(change|effect|delta|diff|residual|variance)\b/i;

function isNumericCell(value: unknown): value is string | number {
  return typeof value === 'number' || (typeof value === 'string' && NUM_RE.test(value.trim()));
}

function formatCell(value: unknown, column: string): string {
  if (value === null || value === undefined) return '—';
  if (!isNumericCell(value)) return String(value);
  const raw = String(value).trim();
  const num = Number(raw);
  if (!Number.isFinite(num)) return raw;
  // Keep 4-digit years and ID-like integer columns unformatted.
  if (Number.isInteger(num) && (Math.abs(num) >= 1900 && Math.abs(num) <= 2100 || /\b(year|id|number|code)\b/i.test(column))) {
    return raw;
  }
  const hasDecimal = raw.includes('.');
  const fracDigits = hasDecimal ? Math.min(raw.split('.')[1].length, 2) : 0;
  return num.toLocaleString('en-US', {
    minimumFractionDigits: fracDigits,
    maximumFractionDigits: 2,
  });
}

function formatFindingText(text: string): string {
  // Add thousand separators to 5+ digit numbers or 4+ digit decimals while leaving years (e.g. 2004) and codes untouched.
  return text.replace(/(?<![A-Za-z0-9_])(-?)(\d{4,})(\.\d+)?(?![A-Za-z0-9_])/g, (match, sign, intPart, decPart = '') => {
    const n = Number(intPart);
    if (!decPart && intPart.length === 4 && n >= 1900 && n <= 2100) return match;
    if (!decPart && intPart.length === 4) return match;
    const formattedInt = n.toLocaleString('en-US');
    const formattedDec = decPart ? Number(`0${decPart}`).toFixed(Math.min(decPart.length - 1, 2)).slice(1) : '';
    return `${sign}${formattedInt}${formattedDec}`;
  });
}

function parseReviewerStep(detail: string): { verdict?: string; body: string } {
  const match = detail.match(/^(accept_with_gap|accept|reject):\s*(.*)$/s);
  if (!match) return { body: detail };
  return { verdict: match[1], body: match[2] };
}

function ResultChart({ evidence }: { evidence: Evidence }) {
  const { columns, rows } = evidence;
  if (columns.length !== 2 || rows.length < 2 || rows.length > 12) return null;
  const labels = rows.map(([label]) => label);
  const values = rows.map(([, value]) => (isNumericCell(value) ? Number(value) : NaN));
  if (!labels.every(label => typeof label === 'string' && label.trim() && /\D/.test(label))
      || new Set(labels).size !== labels.length || !values.every(Number.isFinite)) return null;
  const max = Math.max(...values.map(Math.abs));
  if (!max) return null;
  const hasNegative = values.some(value => value < 0);
  return (
    <figure aria-hidden="true">
      <figcaption>{columns[1]} by {columns[0]}</figcaption>
      {values.map((value, index) => (
        <div className="bar-row" key={index}>
          <span title={String(labels[index])}>{labels[index]}</span>
          <div className={hasNegative ? 'track diverging' : 'track'}>
            <i className={value < 0 ? 'negative' : ''} style={{ width: (hasNegative ? 50 : 100) * Math.abs(value) / max + '%' }} />
          </div>
          <span className="num">{formatCell(rows[index][1], columns[1])}</span>
        </div>
      ))}
    </figure>
  );
}

function EvidenceCard({ item, prefix, chart, cited }: { item: Evidence; prefix: string; chart: boolean; cited: boolean }) {
  const [expanded, setExpanded] = useState(false);
  const isPython = Boolean(item.code || item.calculation);
  const numericCols = item.columns.map((_, colIdx) =>
    item.rows.length > 0 && item.rows.every(row => row[colIdx] === null || isNumericCell(row[colIdx])));
  const deltaCols = item.columns.map(col => DELTA_COL_RE.test(col));

  return (
    <section className={cited ? 'evidence evidence-cited' : 'evidence evidence-input'} id={prefix + item.id}>
      <div className="evidence-title">
        <div className="evidence-heading">
          <span className="cite-pill">{item.id}</span>
          <h3>{item.title}</h3>
          <span className={isPython ? 'kind-chip kind-python' : 'kind-chip kind-sql'}>
            {isPython ? 'Python' : 'SQL'}
          </span>
        </div>
        <span className="evidence-meta">
          {item.rows.length} {item.rows.length === 1 ? 'row' : 'rows'}
          {item.duration_ms > 0 ? ` · ${item.duration_ms} ms` : ''}
        </span>
      </div>
      {item.objective && (
        <p className="handoff">{item.objective}</p>
      )}
      {chart && <ResultChart evidence={item} />}
      {item.rows.length > 0 && (
        <div className="table-scroll" tabIndex={0} role="region" aria-label={item.title + ' results'}>
          <table>
            <thead>
              <tr>
                {item.columns.map((column, j) => (
                  <th scope="col" key={column} className={numericCols[j] ? 'num' : undefined}>{column}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {item.rows.slice(0, expanded ? item.rows.length : 8).map((row, i) => (
                <tr key={i}>
                  {row.map((value, j) => {
                    const num = numericCols[j] && isNumericCell(value) ? Number(value) : null;
                    const tone = num !== null && deltaCols[j]
                      ? (num < 0 ? ' val-neg' : num > 0 ? ' val-pos' : '')
                      : '';
                    return (
                      <td key={j} className={(numericCols[j] ? 'num' : '') + tone}>
                        {formatCell(value, item.columns[j])}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {item.rows.length > 8 && (
        <button type="button" className="text-button" onClick={() => setExpanded(!expanded)}>
          {expanded ? 'Show fewer rows' : `Show all ${item.rows.length} rows`}
        </button>
      )}
      <div className="evidence-footer">
        {item.sql && <details className="code-toggle"><summary>View SQL</summary><pre>{item.sql}</pre></details>}
        {item.code && <details className="code-toggle"><summary>View executed Python</summary><pre>{item.code}</pre></details>}
        {item.sources.length > 0 && (
          <div className="sources">Calculated from {item.sources.map(id => <a className="cite-pill" key={id} href={'#' + prefix + id}>{id}</a>)}</div>
        )}
      </div>
    </section>
  );
}

function Answer({ result, index }: { result: Analysis; index: number }) {
  const prefix = `answer-${index}-`;
  const citedIds = new Set(result.citations);
  const evidence = [
    ...result.evidence.filter(item => citedIds.has(item.id)),
    ...result.evidence.filter(item => !citedIds.has(item.id)),
  ];
  const metaParts: string[] = [];
  if (result.sql_attempts > 0) metaParts.push(`${result.sql_attempts} SQL`);
  if ((result.sandbox_runs ?? 0) > 0) metaParts.push(`${result.sandbox_runs} Python`);
  if (result.steps.length > 0) metaParts.push(`${result.steps.length} steps`);

  return (
    <div className="answer">
      <div className="answer-header">
        <span className={`status-pill status-${result.status}`}>{statuses[result.status]}</span>
        {metaParts.length > 0 && <span className="answer-meta">{metaParts.join(' · ')}</span>}
      </div>

      {result.findings.length > 0 ? (
        <div className="findings-list">
          {result.findings.map((finding, i) => {
            const ids = finding.evidence_ids?.length ? finding.evidence_ids : [finding.evidence_id];
            return (
              <div key={i} className="finding-card">
                {result.findings.length > 1 && <span className="finding-index">{i + 1}</span>}
                <div className="finding-body">
                  <p className="answer-text">{formatFindingText(finding.statement)}</p>
                  <div className="finding-cites">
                    {ids.map(id => (
                      <a key={id} className="cite-pill" href={'#' + prefix + id} aria-label={`Evidence ${id}`}>
                        {id}
                      </a>
                    ))}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        <p className="answer-text answer-plain">{formatFindingText(result.answer)}</p>
      )}

      {result.limitations.length > 0 && (
        <div className="limitations-box">
          {result.limitations.map(note => <p className="limitation" key={note}>{note}</p>)}
        </div>
      )}

      {result.steps.length > 0 && (
        <details className="trace-panel" open={result.steps.length > 2}>
          <summary>
            <span>Investigation trace</span>
            <span className="trace-count">{result.steps.length} steps</span>
          </summary>
          <ol className="trace-list">
            {result.steps.map((step, n) => {
              const parsed = step.agent === 'reviewer' ? parseReviewerStep(step.detail) : { body: step.detail };
              return (
                <li key={n} className="trace-item">
                  <span className={`agent-badge agent-${step.agent}`}>{agentLabels[step.agent] || step.agent}</span>
                  <div className="trace-content">
                    {parsed.verdict && (
                      <span className={`verdict-badge verdict-${parsed.verdict}`}>
                        {parsed.verdict.replace(/_/g, ' ')}
                      </span>
                    )}
                    <span className="trace-detail">{parsed.body}</span>
                  </div>
                  {step.evidence_id && (
                    <a className="cite-pill" href={'#' + prefix + step.evidence_id}>{step.evidence_id}</a>
                  )}
                </li>
              );
            })}
          </ol>
        </details>
      )}

      {evidence.length > 0 && (
        <div className="evidence-section">
          <div className="section-label">Supporting evidence</div>
          {evidence.map((item, i) => (
            <EvidenceCard
              key={item.id}
              item={item}
              prefix={prefix}
              chart={i === 0}
              cited={citedIds.has(item.id)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

export default function App() {
  const [catalog, setCatalog] = useState<Catalog>();
  const [connectionError, setConnectionError] = useState('');
  const [connecting, setConnecting] = useState(true);
  const [question, setQuestion] = useState('');
  const [turns, setTurns] = useState<Turn[]>([]);
  const [busy, setBusy] = useState(false);

  async function connect() {
    setConnecting(true);
    setConnectionError('');
    try {
      setCatalog(await getCatalog());
    } catch (error) {
      setConnectionError((error as Error).message);
    } finally {
      setConnecting(false);
    }
  }

  useEffect(() => { void connect(); }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = question.trim();
    if (text.length < 2 || busy || !catalog) return;
    const history = turns.flatMap(turn => turn.result
      ? [{ question: turn.question, answer: turn.result.answer.slice(0, 2500) }]
      : []).slice(-3);
    setQuestion('');
    setBusy(true);
    setTurns([...turns, { question: text }]);
    try {
      setTurns([...turns, { question: text, result: await ask(text, history) }]);
    } catch (error) {
      setTurns([...turns, { question: text, error: (error as Error).message }]);
      setQuestion(text);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="shell">
      <header className="topbar">
        <a className="identity" href="./">Multi-Agent Data Analyst</a>
        <button type="button" className="secondary" disabled={busy || turns.length === 0}
          onClick={() => { setTurns([]); setQuestion(''); }}>New conversation</button>
      </header>
      <div className="layout">
        <aside aria-label="Database">
          <div className="database">
            <span className={catalog ? 'dot connected' : 'dot'} />
            <div><span className="eyebrow">Database</span><strong>{catalog?.database || 'MySQL'}</strong></div>
          </div>
          {connecting && <p className="quiet" role="status">Connecting…</p>}
          {connectionError && <div role="alert">
            <p className="quiet">{connectionError}</p>
            <button type="button" className="text-button" onClick={() => void connect()}>Retry connection</button>
          </div>}
          {catalog && <details className="catalog" open>
            <summary>Tables and views <span>{Object.keys(catalog.tables).length}</span></summary>
            {Object.entries(catalog.tables).map(([name, table]) => (
              <details key={name}><summary>{name}</summary>
                <ul>{Object.entries(table.columns).map(([column, type]) => <li key={column}>{column} <small>{type}</small></li>)}</ul>
              </details>
            ))}
          </details>}
        </aside>
        <main>
          {turns.length === 0 && <div className="welcome">
            <h1>Ask your database</h1>
            <p>Explore a metric, compare periods, or investigate a change. Each answer comes with the rows and SQL behind it.</p>
          </div>}
          {turns.map((turn, index) => (
            <article className="turn" key={index}>
              <p className="question">{turn.question}</p>
              {turn.result && <Answer result={turn.result} index={index} />}
              {turn.error && <p className="error" role="alert">{turn.error}</p>}
            </article>
          ))}
          {busy && <p className="progress" role="status">Checking your database…</p>}
          <form className="composer" onSubmit={submit}>
            <label htmlFor="question">{turns.length ? 'Ask a follow-up' : 'Your question'}</label>
            <div className="input-row">
              <input id="question" value={question} onChange={event => setQuestion(event.target.value)}
                placeholder="What would you like to know?" maxLength={1000} disabled={!catalog || busy} />
              <button type="submit" disabled={busy || !catalog || question.trim().length < 2}>Ask</button>
            </div>
          </form>
        </main>
      </div>
    </div>
  );
}
