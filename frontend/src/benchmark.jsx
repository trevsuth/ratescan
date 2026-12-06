import React, { useRef, useState } from 'react';
import { api, usePoll } from './api.js';
import { Pairwise } from './pairwise.jsx';
import { PdfParserSelect, parserLabel } from './pdf-parser.jsx';
import { CommoditySelect, commodityLabel } from './commodity.jsx';

const active = new Set(['queued', 'running']);
const suggestedModels = [
  { tag: 'llama3.2:3b', size: '2.0 GB', role: 'Lightweight candidate' },
  { tag: 'gemma3:4b', size: '3.4 GB', role: 'Small alternative' },
  { tag: 'qwen2.5:7b-instruct', size: '4.7 GB', role: 'RateScan baseline' },
  { tag: 'mistral-nemo:12b', size: '7.1 GB', role: 'Larger extraction candidate' },
  { tag: 'phi4:14b', size: '9.1 GB', role: 'Larger candidate or judge' },
];
const runState = {
  queued: 'Queued', reading: 'Reading PDF', mapping: 'Mapping', extracting: 'Extracting',
  completed: 'Complete', partial: 'Completed with issues', stopped: 'Stopped', failed: 'Failed',
};

function metricFraction(numerator, denominator) {
  return denominator == null ? '—' : `${numerator} / ${denominator}`;
}

function ReferenceResults({ comparison, rows }) {
  const components = [
    ['amounts', 'Numeric rates'],
    ['tier_boundaries', 'Tier boundaries'],
    ['periods', 'Charge periods'],
  ];
  return <div className="table-wrap">
    <table>
      <caption>Golden record matches · {comparison.golden_filename}</caption>
      <thead><tr><th>Model</th><th>Expected schedules found</th>
        {comparison.golden_complete_document && <th>Reported schedules matched</th>}
        <th>Expected charges matched</th><th>Reported charges matched</th>
        {components.map(([key, label]) => <th key={key}>{label}</th>)}</tr></thead>
      <tbody>{rows.map(run => {
        const reference = run.reference || {};
        return <tr key={run.model}>
          <th scope="row">{run.model}</th>
          <td>{metricFraction(reference.schedules_matched, reference.schedules_expected)}</td>
          {comparison.golden_complete_document && <td>{metricFraction(reference.schedules_matched, reference.schedules_reported)}</td>}
          <td>{metricFraction(reference.charges_matched, reference.charges_expected)}</td>
          <td>{metricFraction(reference.charges_matched, reference.charges_reported)}</td>
          {components.map(([key]) => {
            const score = reference.components?.[key];
            return <td key={key}>{metricFraction(score?.matched, score?.expected || null)}</td>;
          })}
        </tr>;
      })}</tbody>
    </table>
    <p className="meta">{comparison.golden_complete_document
      ? 'The reference covers the full document. Extra schedules and charges count against reported matches.'
      : 'The reference covers selected schedules. Reported charge matches count only charges in those schedules.'}</p>
    <p className="meta">Component scores count matching reference values independently within each schedule and charge type.</p>
  </div>;
}

function ModelResults({ comparison }) {
  const rows = comparison.models.map(model => comparison.runs.find(run => run.model === model) || { model });
  return <>
    <div className="table-wrap">
      <table>
        <caption>Comparison results</caption>
        <thead><tr><th>Model</th><th>Status</th><th>Time</th><th>Excerpts attempted</th><th>Seconds per excerpt</th><th>Extraction issues</th>
          <th>Validation findings</th><th>Unresolved ranges</th><th>Schedules without findings</th><th>Charges</th><th>Amount citations</th></tr></thead>
        <tbody>{rows.map(run => <tr key={run.model}>
          <th scope="row">{run.model}</th>
          <td>{runState[run.status] || (active.has(comparison.status) ? 'Waiting' : 'Not run')}</td>
          <td>{run.elapsed_seconds == null ? '—' : `${run.elapsed_seconds.toFixed(2)} s`}</td>
          <td>{run.planned ? `${run.processed} / ${run.planned}` : '—'}</td>
          <td>{run.seconds_per_excerpt == null ? '—' : run.seconds_per_excerpt.toFixed(2)}</td>
          <td>{run.extraction_issues ?? '—'}</td><td>{run.validation_issues ?? '—'}</td><td>{run.unresolved_ranges ?? '—'}</td>
          <td>{metricFraction(run.schedules - (run.schedules_with_findings ?? 0), run.schedules)}</td><td>{run.charges ?? '—'}</td>
          <td>{metricFraction(run.cited_charge_amounts, run.charge_amounts)}</td>
        </tr>)}</tbody>
      </table>
    </div>
    {comparison.golden_filename && <ReferenceResults comparison={comparison} rows={rows} />}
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
  const [chosenModels, setModels] = useState([]);
  const [file, setFile] = useState(null);
  const [parser, setParser] = useState('docling');
  const [commodity, setCommodity] = useState('all');
  const [golden, setGolden] = useState(null);
  const goldenPicker = useRef(null);
  const modelInput = useRef(null);
  const [tag, setTag] = useState('');
  const [libraryError, setLibraryError] = useState('');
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
  const installed = catalog?.models ?? [];
  const models = chosenModels.filter(model => installed.includes(model));
  const libraryBusy = busy || downloading || running || scanRunning;

  function toggle(model) {
    setModels(models.includes(model) ? models.filter(item => item !== model) : [...models, model]);
  }

  async function download(event) {
    event.preventDefault();
    setBusy(true);
    setLibraryError('');
    try {
      const data = await api('/models/pull', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ model: tag }),
      });
      setCatalog(current => ({ ...current, download: data }));
      setTag('');
    } catch (problem) {
      setLibraryError(problem.message);
    } finally {
      setBusy(false);
    }
  }

  async function remove(model) {
    if (!window.confirm(`Remove ${model} from Ollama?`)) return;
    setBusy(true);
    setLibraryError('');
    try {
      await api('/models', {
        method: 'DELETE', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ model }),
      });
      setCatalog(current => ({ ...current, models: current.models.filter(name => name !== model) }));
      setModels(current => current.filter(name => name !== model));
    } catch (problem) {
      setLibraryError(problem.message);
    } finally {
      setBusy(false);
    }
  }

  async function start(event) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const query = new URLSearchParams({ filename: file.name, parser, commodity });
      models.forEach(model => query.append('model', model));
      const payload = golden ? new FormData() : file;
      if (golden) {
        payload.set('pdf', file);
        payload.set('golden', golden);
      }
      const { benchmark_id } = await api(`/benchmarks?${query}`, {
        method: 'POST',
        headers: golden ? undefined : { 'Content-Type': 'application/pdf' },
        body: payload,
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
      <h1>Model Administration</h1>
    </div>
    <section className="panel model-library">
      <h2>Ollama model library</h2>
      {catalogError && <p className="error" role="alert">{catalogError}</p>}
      {libraryError && <p className="error" role="alert">{libraryError}</p>}
      {catalog && !installed.length && <p className="meta">No models installed.</p>}
      {!!installed.length && <ul className="installed-models">{installed.map(model => <li key={model}>
        <span>{model}</span>
        <button type="button" className="secondary" aria-label={`Remove ${model}`} disabled={libraryBusy}
          onClick={() => { void remove(model); }}>Remove</button>
      </li>)}</ul>}
      <form className="download-row" onSubmit={event => { void download(event); }}>
        <label>Model name or tag <input ref={modelInput} value={tag} onChange={event => setTag(event.target.value)} placeholder="qwen2.5:3b" required /></label>
        <button type="submit" className="secondary" disabled={libraryBusy}>Download model</button>
      </form>
      {downloading && <p role="status">{catalog.download.model} · {catalog.download.message}</p>}
      {catalog?.download?.status === 'failed' && <p className="error" role="alert">{catalog.download.message}</p>}
    </section>
    <details className="panel model-library suggested-models">
      <summary>Suggested models</summary>
      <p className="meta">Start with the RateScan baseline and one lightweight candidate. Sizes are approximate downloads.</p>
      <ul className="installed-models">{suggestedModels.map(model => (
        <li key={model.tag}>
          <span><code>{model.tag}</code><br /><small className="meta">{model.role} · {model.size}</small></span>
          {installed.includes(model.tag) ? <span className="status ready">Installed</span> :
            <button type="button" className="secondary" aria-label={`Use tag ${model.tag}`} onClick={() => {
              setTag(model.tag);
              modelInput.current.focus();
            }}>Use tag</button>}
        </li>
      ))}</ul>
    </details>
    <div className="intro comparison-intro">
      <h2>Model comparison</h2>
      <p>Run 2–4 Ollama models on the same tariff PDF with the same extraction settings. Models run one at a time.</p>
    </div>
    <div className="setup-grid">
      <section className="panel">
        <fieldset className="model-options">
          <legend>Choose 2–4 models</legend>
          {installed.map(model => <label key={model}>
            <input type="checkbox" checked={models.includes(model)} disabled={!models.includes(model) && models.length >= 4}
              onChange={() => toggle(model)} /> {model}
          </label>)}
          {catalog && !installed.length && <p>Download models to start a comparison.</p>}
        </fieldset>
      </section>
      <section className="panel">
        <h2>Comparison PDF</h2>
        <form onSubmit={event => { void start(event); }}>
          <label className="file-picker"><span>{file?.name || 'Choose a PDF'}</span>
            <input type="file" aria-label="Comparison PDF" accept=".pdf,application/pdf" onChange={event => setFile(event.target.files[0] || null)} />
          </label>
          <PdfParserSelect value={parser} onChange={setParser} />
          <CommoditySelect value={commodity} onChange={setCommodity} />
          <p className="meta">Validation is on for every model. Text-based PDF, up to 30 MB and 500 pages.</p>
          <p className="validation-option">Golden record (optional)</p>
          <label className="file-picker"><span>{golden?.name || 'Choose a golden-record JSON file'}</span>
            <input type="file" ref={goldenPicker} aria-label="Golden record (optional)" accept=".json,application/json"
              onChange={event => setGolden(event.target.files[0] || null)} />
          </label>
          {golden && <button type="button" className="text-button" onClick={() => {
            setGolden(null);
            goldenPicker.current.value = '';
          }}>Remove golden record</button>}
          {golden?.size > 1024 * 1024 && <p className="error">The golden record must be 1 MB or smaller.</p>}
          <p className="meta">Upload verified rates to measure matches. <a href="/golden-record.example.json" download>Download example JSON</a></p>
          {scanRunning && <p className="meta">Finish or stop the current scan to compare models.</p>}
          <button type="submit" disabled={busy || downloading || running || scanRunning || !file || file.size > 30 * 1024 * 1024 || golden?.size > 1024 * 1024 || models.length < 2}>Run comparison</button>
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
          {item.filename} · {parserLabel(item.parser)} · {commodityLabel(item.commodity)} · {new Date(item.created_at).toLocaleString()} · {item.status}
        </option>)}
      </select></label>
      {result && <>
        {active.has(result.status) && <button type="button" className="secondary" disabled={busy} onClick={() => { void stop(); }}>Stop comparison</button>}
        {result.error && <p className="error" role="alert">{result.error}</p>}
        <ModelResults comparison={result} />
        {!active.has(result.status) && <Pairwise key={result.benchmark_id}
          comparison={result} installed={catalog?.models || []} />}
        <p className="meta">Time includes PDF processing and model loading. Ollama may already have a model cached. Findings flag potential problems. Amount citation counts show how often a charge has a source quote. Review the PDF to verify what the quote supports.</p>
      </>}
    </section>
  </>;
}
