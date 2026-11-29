import React, { useState } from 'react';
import { api, usePoll } from './api.js';

const active = new Set(['queued', 'running']);
const runState = {
  queued: 'Queued', reading: 'Reading PDF', mapping: 'Mapping', extracting: 'Extracting',
  completed: 'Complete', partial: 'Completed with issues', stopped: 'Stopped', failed: 'Failed',
};

function ModelResults({ comparison }) {
  const rows = comparison.models.map(model => comparison.runs.find(run => run.model === model) || { model });
  return <>
    <div className="table-wrap">
      <table>
        <caption>Comparison results</caption>
        <thead><tr><th>Model</th><th>Status</th><th>Time</th><th>Excerpts attempted</th><th>Extraction issues</th>
          <th>Validation findings</th><th>Unresolved ranges</th><th>Schedules</th><th>Charges</th></tr></thead>
        <tbody>{rows.map(run => <tr key={run.model}>
          <th scope="row">{run.model}</th>
          <td>{runState[run.status] || (active.has(comparison.status) ? 'Waiting' : 'Not run')}</td>
          <td>{run.elapsed_seconds == null ? '—' : `${run.elapsed_seconds.toFixed(2)} s`}</td>
          <td>{run.planned ? `${run.processed} / ${run.planned}` : '—'}</td>
          <td>{run.extraction_issues ?? '—'}</td><td>{run.validation_issues ?? '—'}</td><td>{run.unresolved_ranges ?? '—'}</td>
          <td>{run.schedules ?? '—'}</td><td>{run.charges ?? '—'}</td>
        </tr>)}</tbody>
      </table>
    </div>
    {rows.filter(run => run.error || run.findings?.length).map(run => <details key={run.model}>
      <summary>{run.model} findings</summary>
      {run.error && <p className="error">{run.error}</p>}
      <ul>{run.findings?.map((finding, i) => <li key={i}>Pages {finding.pages} · {finding.message}</li>)}</ul>
    </details>)}
  </>;
}

export function Benchmark({ scanRunning }) {
  const [catalog, setCatalog] = useState(null);
  const [history, setHistory] = useState([]);
  const [selected, setSelected] = useState(null);
  const [comparison, setComparison] = useState(null);
  const [models, setModels] = useState([]);
  const [file, setFile] = useState(null);
  const [tag, setTag] = useState('');
  const [catalogError, setCatalogError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  usePoll(() => api('/models'), 'models', 2000, data => { setCatalog(data); setCatalogError(''); }, setCatalogError);
  usePoll(() => api('/benchmarks'), 'benchmarks', 2000, rows => {
    setHistory(rows);
    setSelected(current => current ?? rows[0]?.benchmark_id ?? null);
  }, setError);
  const result = comparison?.benchmark_id === selected ? comparison : null;
  usePoll(() => api(`/benchmarks/${selected}`), selected, 1200, setComparison, setError);
  const running = active.has(result?.status) || history.some(item => active.has(item.status));
  const downloading = catalog?.download?.status === 'pulling';

  function toggle(model) {
    setModels(current => current.includes(model)
      ? current.filter(item => item !== model)
      : [...current, model]);
  }

  async function download(event) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const data = await api('/models/pull', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ model: tag }),
      });
      setCatalog(current => ({ ...current, download: data }));
    } catch (problem) {
      setError(problem.message);
    } finally {
      setBusy(false);
    }
  }

  async function start(event) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const query = new URLSearchParams({ filename: file.name });
      models.forEach(model => query.append('model', model));
      const { benchmark_id } = await api(`/benchmarks?${query}`, {
        method: 'POST', headers: { 'Content-Type': 'application/pdf' }, body: file,
      });
      setSelected(benchmark_id);
    } catch (problem) {
      setError(problem.message);
    } finally {
      setBusy(false);
    }
  }

  async function stop() {
    setBusy(true);
    setError('');
    try {
      await api(`/benchmarks/${selected}/stop`, { method: 'POST' });
      setComparison(await api(`/benchmarks/${selected}`));
    } catch (problem) {
      setError(problem.message);
    } finally {
      setBusy(false);
    }
  }

  return <>
    <div className="intro">
      <h1>Model comparison</h1>
      <p>Run 2–4 Ollama models on the same tariff PDF with the same extraction settings. Models run one at a time.</p>
    </div>
    <div className="setup-grid">
      <section className="panel">
        <h2>Installed models</h2>
        {catalogError && <p className="error" role="alert">{catalogError}</p>}
        <fieldset className="model-options">
          <legend>Choose 2–4 models</legend>
          {catalog?.models.map(model => <label key={model}>
            <input type="checkbox" checked={models.includes(model)} disabled={!models.includes(model) && models.length >= 4}
              onChange={() => toggle(model)} /> {model}
          </label>)}
          {catalog?.models.length === 0 && <p>No models installed.</p>}
        </fieldset>
        <form className="download-row" onSubmit={event => { void download(event); }}>
          <label>Model name or tag <input value={tag} onChange={event => setTag(event.target.value)} placeholder="qwen2.5:3b" required /></label>
          <button type="submit" className="secondary" disabled={busy || downloading || running || scanRunning}>Download model</button>
        </form>
        {downloading && <p role="status">{catalog.download.model} · {catalog.download.message}</p>}
        {catalog?.download?.status === 'failed' && <p className="error" role="alert">{catalog.download.message}</p>}
      </section>
      <section className="panel">
        <h2>Comparison PDF</h2>
        <form onSubmit={event => { void start(event); }}>
          <label className="file-picker"><span>{file?.name || 'Choose a PDF'}</span>
            <input type="file" aria-label="Comparison PDF" accept=".pdf,application/pdf" onChange={event => setFile(event.target.files[0] || null)} />
          </label>
          <p className="meta">Validation is on for every model. Text-based PDF, up to 30 MB and 500 pages.</p>
          {scanRunning && <p className="meta">Finish or stop the current scan to compare models.</p>}
          <button type="submit" disabled={busy || downloading || running || scanRunning || !file || file.size > 30 * 1024 * 1024 || models.length < 2}>Run comparison</button>
          {file?.size > 30 * 1024 * 1024 && <p className="error">PDFs must be 30 MB or smaller.</p>}
        </form>
      </section>
    </div>
    {error && <p className="error" role="alert">{error}</p>}
    <section className="panel comparison-results">
      <h2>Comparison history</h2>
      <label>Run <select value={selected || ''} onChange={event => setSelected(event.target.value)}>
        {!history.some(item => item.benchmark_id === selected) && <option value={selected || ''}>{selected ? 'Loading comparison…' : 'No comparisons yet'}</option>}
        {history.map(item => <option key={item.benchmark_id} value={item.benchmark_id}>
          {item.filename} · {new Date(item.created_at).toLocaleString()} · {item.status}
        </option>)}
      </select></label>
      {result && <>
        {active.has(result.status) && <button type="button" className="secondary" disabled={busy} onClick={() => { void stop(); }}>Stop comparison</button>}
        {result.error && <p className="error" role="alert">{result.error}</p>}
        <ModelResults comparison={result} />
        <p className="meta">Time includes PDF processing and model loading. Ollama may already have a model cached. Findings flag potential problems. A model that extracts fewer charges can show fewer findings, so compare output counts too.</p>
      </>}
    </section>
  </>;
}
