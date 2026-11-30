import React, { useState } from 'react';
import { api } from './api.js';

const verdictLabels = {
  a_supported: 'Model A supported',
  b_supported: 'Model B supported',
  both_supported: 'Both supported',
  neither_supported: 'Neither supported',
  uncertain: 'Uncertain',
};

const referenceLabels = {
  matches: 'Matches reference', differs: 'Differs from reference',
  missing: 'Expected entry missing', extra: 'Extra entry',
};

function Evidence({ item, pdf }) {
  const citations = item.citations || [];
  if (citations.length) {
    return <details>
      <summary>Source citations ({citations.length})</summary>
      {citations.map((cite, index) => <blockquote key={index}>
        {pdf ? <a href={`${pdf}#page=${cite.page}`} target="_blank" rel="noreferrer">PDF page {cite.page}</a>
          : <small>PDF page {cite.page}</small>}
        <p>{cite.snippet}</p>
      </blockquote>)}
    </details>;
  }
  return pdf && item.page_range && <a href={`${pdf}#page=${item.page_range[0]}`} target="_blank" rel="noreferrer">
    PDF pages {item.page_range.join('–')}
  </a>;
}

function Output({ item, pdf, kind, absent = 'Missing from output' }) {
  if (!item) return <span className="meta">{absent}</span>;
  if (kind === 'schedule') return <><span>Schedule present</span> <Evidence item={item} pdf={pdf} /></>;
  return <>
    <strong>{item.value ?? 'No amount'} {item.unit || ''}</strong>
    <div className="meta">{[item.type, item.phase && `${item.phase}-phase`, ...item.period_names].filter(Boolean).join(' · ')}</div>
    {item.periods.map((period, index) => <div key={index}>
      {period.windows.map((window, i) => <small key={i} className="pair-window">
        {[period.name, window.season, window.months?.length && `months ${window.months.join(', ')}`,
          window.season_start && window.season_end && `${window.season_start}–${window.season_end}`,
          window.days?.length && window.days.join(', '),
          window.start && window.end && `${window.start}–${window.end}`,
          window.timezone, window.holiday_rule].filter(Boolean).join(' · ')}
      </small>)}
    </div>)}
    {item.tiers?.length > 0 && <details><summary>Tier details</summary><pre>{JSON.stringify(item.tiers, null, 2)}</pre></details>}
    <Evidence item={item} pdf={pdf} />
  </>;
}

export function Pairwise({ comparison, installed }) {
  const models = comparison.models;
  const endpoint = `/benchmarks/${comparison.benchmark_id}`;
  const [a, setA] = useState(models[0]);
  const [b, setB] = useState(models[1]);
  const [judge, setJudge] = useState('');
  const [report, setReport] = useState(null);
  const [loading, setLoading] = useState(false);
  const [judging, setJudging] = useState(null);
  const [judgments, setJudgments] = useState({});
  const [error, setError] = useState('');
  const current = report?.a === a && report?.b === b ? report : null;
  const pdf = current?.has_pdf ? `/api/v1${endpoint}/pdf` : null;

  async function compare(event) {
    event.preventDefault();
    setLoading(true);
    setError('');
    setJudgments({});
    try {
      const query = new URLSearchParams({ a, b });
      const result = await api(`${endpoint}/differences?${query}`);
      setReport({ ...result, a, b });
    } catch (problem) {
      setError(problem.message);
    } finally {
      setLoading(false);
    }
  }

  async function assess(row) {
    const participant = models.includes(judge);
    if (participant && !window.confirm(
      `${judge} participated in this comparison. It may repeat or favor its own extraction. An independent judge is preferable. Continue?`
    )) return;
    setJudging(row.id);
    setError('');
    try {
      const result = await api(`${endpoint}/judge`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ a, b, difference_id: row.id, judge_model: judge, acknowledge_participant: participant }),
      });
      setJudgments(previous => ({ ...previous, [row.id]: result }));
    } catch (problem) {
      setError(problem.message);
    } finally {
      setJudging(null);
    }
  }

  return <section className="pairwise">
    <h3>Pairwise differences</h3>
    <form className="pair-controls" onSubmit={event => { void compare(event); }}>
      <label>Model A <select value={a} onChange={event => setA(event.target.value)} disabled={loading || !!judging}>
        {models.map(model => <option key={model}>{model}</option>)}
      </select></label>
      <label>Model B <select value={b} onChange={event => setB(event.target.value)} disabled={loading || !!judging}>
        {models.map(model => <option key={model}>{model}</option>)}
      </select></label>
      <button type="submit" disabled={a === b || loading || !!judging}>{loading ? 'Comparing…' : 'Show differences'}</button>
    </form>
    {error && <p className="error" role="alert">{error}</p>}
    {current && current.rows.length === 0 && <p>No differences found.</p>}
    {current && current.rows.length > 0 && <>
      <p className="meta">A difference without a golden record is a disagreement to review against the PDF.</p>
      {pdf ? <label className="judge-picker">Judge model (optional)
        <select value={judge} onChange={event => setJudge(event.target.value)} disabled={!!judging}>
          <option value="">Choose an installed model</option>
          {installed.map(model => <option key={model} value={model}>{model}{models.includes(model) ? ' (participant)' : ''}</option>)}
        </select>
      </label> : <p className="meta">This comparison was saved without its PDF. Rerun it to enable source links and judging.</p>}
      <div className="table-wrap"><table>
        <caption>{current.rows.length} differences</caption>
        <thead><tr><th>Schedule</th><th>A · {a}</th><th>B · {b}</th>
          {comparison.golden_filename && <th>Golden record</th>}<th>Judge</th></tr></thead>
        <tbody>{current.rows.map(row => {
          const judgment = judgments[row.id];
          return <tr key={row.id}>
            <th scope="row">{row.schedule}<small className="pair-window">{row.kind === 'charge' ? 'Charge' : 'Schedule'}</small></th>
            <td><Output item={row.a} pdf={pdf} kind={row.kind} />
              {row.reference_status?.[0] && <small className="pair-window">{referenceLabels[row.reference_status[0]]}</small>}</td>
            <td><Output item={row.b} pdf={pdf} kind={row.kind} />
              {row.reference_status?.[1] && <small className="pair-window">{referenceLabels[row.reference_status[1]]}</small>}</td>
            {comparison.golden_filename && <td><Output item={row.reference} kind={row.kind}
              absent={row.reference_applies ? 'Missing from golden record' : 'Outside reference scope'} /></td>}
            <td>
              {pdf && (row.a || row.b) && <button type="button" className="text-button" disabled={!judge || !!judging}
                onClick={() => { void assess(row); }}>{judging === row.id ? 'Judging…' : 'Judge difference'}</button>}
              {judgment && <div className="judge-result">
                <strong>{verdictLabels[judgment.verdict]}</strong>
                <small>{judgment.judge_model}{judgment.participant && ' · Participating judge'}</small>
                <p>{judgment.explanation}</p>
                {judgment.quote && judgment.page && <blockquote>
                  <a href={`${pdf}#page=${judgment.page}`} target="_blank" rel="noreferrer">PDF page {judgment.page}</a>
                  <p>{judgment.quote}</p>
                </blockquote>}
              </div>}
            </td>
          </tr>;
        })}</tbody>
      </table></div>
      {pdf && <p className="meta">Judge verdicts are advisory and do not change reference scores or approvals.</p>}
    </>}
  </section>;
}
