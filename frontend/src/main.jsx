import React, { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import './styles.css';

const active = new Set(['queued', 'reading', 'extracting']);
const statuses = {
  queued: 'Queued', reading: 'Reading PDF', extracting: 'Extracting',
  completed: 'Complete', partial: 'Completed with issues', failed: 'Failed',
};
const modelLabels = {
  ready: 'Ready', missing: 'Download required', pulling: 'Downloading',
  failed: 'Download failed', unavailable: 'Offline',
};

async function api(path, options) {
  const response = await fetch('/api/v1' + path, options);
  const data = await response.json().catch(() => null);
  if (response.status === 413) throw new Error('PDFs must be 30 MB or smaller.');
  if (!response.ok) throw new Error(data?.detail || 'RateScan could not reach the API.');
  return data;
}

function usePoll(load, key, interval, onData, onError) {
  useEffect(() => {
    let cancelled = false;
    let timer;
    async function poll() {
      try {
        const value = await load();
        if (!cancelled) onData(value);
      } catch (error) {
        if (!cancelled) onError(error.message);
      } finally {
        if (!cancelled && interval) timer = setTimeout(() => { void poll(); }, interval);
      }
    }
    if (key != null) void poll();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [key, interval]);
}

function Icon({ name, size = 22 }) {
  const paths = {
    mark: 'M3 14h4l3-7 4 11 3-6h4',
    model: 'M8 3v3m8-3v3M8 18v3m8-3v3M3 8h3m-3 8h3m12-8h3m-3 8h3M6 6h12v12H6zM10 10h4v4h-4z',
    upload: 'M12 16V4m-5 5 5-5 5 5M4 16v4h16v-4',
    file: 'M6 3h8l4 4v14H6zM14 3v5h4M9 13h6m-6 4h6',
    history: 'M4 12a8 8 0 1 1 2 5m-2-9v4h4m4-5v5l3 2',
  };
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name]} /></svg>;
}

function Status({ value, children }) {
  return <span className={'status ' + value}>{children}</span>;
}

function Schedule({ schedule }) {
  return (
    <article className="schedule">
      <div className="schedule-head">
        <h4>{schedule.schedule_name}</h4>
        {schedule.schedule_code && <span className="code">{schedule.schedule_code}</span>}
      </div>
      {(schedule.customer_class || schedule.effective_date) && (
        <p className="meta">{[schedule.customer_class, schedule.effective_date && `Effective ${schedule.effective_date}`].filter(Boolean).join(' · ')}</p>
      )}
      {schedule.eligibility.summary && <p>{schedule.eligibility.summary}</p>}
      {schedule.eligibility.exclusions && <p><strong>Exclusions</strong> {schedule.eligibility.exclusions}</p>}
      {Object.entries(schedule.eligibility.rules).some(([, value]) => value != null) && (
        <dl className="rules">
          {Object.entries(schedule.eligibility.rules).filter(([, value]) => value != null).map(([key, value]) => (
            <div key={key}><dt>{({demand_kw_max: 'Maximum demand (kW)', service_voltage: 'Service voltage', geography: 'Geography', metering: 'Metering'})[key]}</dt><dd>{value}</dd></div>
          ))}
        </dl>
      )}
      {schedule.charges.length > 0 && (
        <div className="table-wrap"><table>
          <thead><tr><th>Charge</th><th>Value</th><th>Unit</th><th>Details</th></tr></thead>
          <tbody>{schedule.charges.map((charge, index) => (
            <tr key={index}>
              <td>{charge.type}</td><td>{charge.value ?? '—'}</td><td>{charge.unit ?? '—'}</td>
              <td>
                {[charge.structure, charge.notes].filter(Boolean).join(' · ') || '—'}
                {charge.tiers?.length > 0 && <details><summary>Tiers</summary><pre>{JSON.stringify(charge.tiers, null, 2)}</pre></details>}
              </td>
            </tr>
          ))}</tbody>
        </table></div>
      )}
      <details className="citations">
        <summary>Source citations ({schedule.citations.length})</summary>
        {schedule.citations.map((cite, index) => (
          <blockquote key={index}><small>Page {cite.page} · {cite.field}</small><div>{cite.snippet}</div></blockquote>
        ))}
      </details>
    </article>
  );
}

function ScanResult({ scan }) {
  if (!scan) return <div className="empty"><Icon name="file" size={30} /><h3>No scan selected</h3><p>Upload a rate book or select a scan from history.</p></div>;
  const running = active.has(scan.status);
  const results = scan.results || [];
  const scheduleCount = results.reduce((sum, batch) => sum + (batch.schedules?.length || 0), 0);
  return (
    <div className="scan-result">
      <div className="section-title"><h3>{scan.filename}</h3><Status value={scan.status}>{statuses[scan.status]}</Status></div>
      <p className="meta">{scan.model} · {new Date(scan.created_at).toLocaleString()}</p>
      {running && <div className="scan-progress" role="status">
        <p>{scan.total ? `${scan.completed} of ${scan.total} page batches processed` : statuses[scan.status]}</p>
        <progress max={scan.total || 1} value={scan.total ? scan.completed : undefined} aria-label="Scan progress" />
        {scan.page_start && <p className="meta">Processing PDF pages {scan.page_start}–{scan.page_end}</p>}
      </div>}
      {scan.error && <p className="error" role="alert">{scan.error}</p>}
      {!running && !scan.error && <p>{scheduleCount} extracted {scheduleCount === 1 ? 'schedule' : 'schedules'}. Review charges and citations against the original PDF.</p>}
      {results.filter(batch => batch.error || batch.schedules?.length).map(batch => (
        <section className="batch" key={batch.page_start}>
          <h4 className="batch-title">PDF pages {batch.page_start}–{batch.page_end}</h4>
          {batch.error && <p className="error">{batch.error}</p>}
          {batch.schedules?.map((schedule, index) => <Schedule key={index} schedule={schedule} />)}
        </section>
      ))}
    </div>
  );
}

function App() {
  const [model, setModel] = useState(null);
  const [history, setHistory] = useState([]);
  const [selected, setSelected] = useState(null);
  const [scan, setScan] = useState(null);
  const [file, setFile] = useState(null);
  const [modelError, setModelError] = useState('');
  const [scanError, setScanError] = useState('');
  const [historyError, setHistoryError] = useState('');
  const [resultError, setResultError] = useState('');
  const [starting, setStarting] = useState(false);
  const [pulling, setPulling] = useState(false);

  usePoll(() => api('/model'), 'model', 2000, value => { setModel(value); setModelError(''); }, setModelError);
  usePoll(() => api('/scans'), 'history', 3000, rows => {
    setHistory(rows);
    setHistoryError('');
    setSelected(current => current ?? rows[0]?.scan_id ?? null);
  }, setHistoryError);
  const selectedScan = scan?.scan_id === selected ? scan : null;
  usePoll(() => api(`/scans/${selected}`), selected, selectedScan && !active.has(selectedScan.status) ? 0 : 1500, value => { setScan(value); setResultError(''); }, setResultError);

  async function pull() {
    setPulling(true);
    setModelError('');
    try {
      setModel(await api('/model/pull', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }));
    } catch (error) {
      setModelError(error.message);
    } finally {
      setPulling(false);
    }
  }

  async function submit(event) {
    event.preventDefault();
    if (!file || starting) return;
    setStarting(true);
    setScanError('');
    try {
      const { scan_id } = await api(`/scans?filename=${encodeURIComponent(file.name)}`, {
        method: 'POST', headers: { 'Content-Type': 'application/pdf' }, body: file,
      });
      setResultError('');
      setSelected(scan_id);
    } catch (error) {
      setScanError(error.message);
    } finally {
      setStarting(false);
    }
  }

  function chooseFile(event) {
    const chosen = event.target.files[0];
    if (chosen?.size > 30 * 1024 * 1024) {
      event.target.value = '';
      setFile(null);
      setScanError('PDFs must be 30 MB or smaller.');
      return;
    }
    setFile(chosen || null);
    setScanError('');
  }

  const scanRunning = history.some(item => active.has(item.status)) || active.has(selectedScan?.status);
  return (
    <>
      <header><div className="shell header-inner"><span className="brand-mark"><Icon name="mark" /></span><span className="brand">RateScan</span><span className="header-note">Utility tariff workbench</span></div></header>
      <main className="shell">
        <div className="intro"><h1>Rate book scanner</h1><p>Extract utility rates from a tariff PDF and review the charges and source citations.</p></div>
        <div className="setup-grid">
          <section className="panel setup">
            <div className="section-title"><span className="section-icon"><Icon name="model" /></span><h2>Extraction model</h2>{model && <Status value={model.status}>{modelLabels[model.status]}</Status>}</div>
            <p className="model-name">{model?.model || 'Checking Ollama…'}</p>
            {model?.status === 'pulling' && <div role="status"><progress aria-label="Model layer download progress" max={model.total || 1} value={model.total ? model.completed : undefined} /><p className="meta download-message">{model.total ? `Downloading model layer · ${Math.floor((model.completed || 0) / model.total * 100)}%` : model.message}</p></div>}
            {model?.status !== 'pulling' && model?.message && <p className="meta">{model.message}</p>}
            {modelError && <p className="error" role="alert">{modelError}</p>}
            {['missing', 'failed'].includes(model?.status) && <button type="button" className="secondary" onClick={pull} disabled={pulling}><Icon name="model" size={18} />{pulling ? 'Starting download…' : 'Download model'}</button>}
          </section>
          <section className="panel setup">
            <div className="section-title"><span className="section-icon"><Icon name="upload" /></span><h2>Upload rate book</h2></div>
            <form onSubmit={submit}>
              <label className="file-picker"><Icon name="file" size={18} /><span>{file?.name || 'Choose a PDF'}</span><input aria-label="Choose a rate book PDF" type="file" accept=".pdf,application/pdf" onChange={chooseFile} /></label>
              <div className="form-actions"><p className="meta">Text-based PDF, up to 30 MB and 500 pages.</p><button type="submit" disabled={!file || model?.status !== 'ready' || scanRunning || starting}>{starting ? 'Uploading…' : scanRunning ? 'Scan running' : 'Run scan'}</button></div>
            </form>
            {scanError && <p className="error" role="alert">{scanError}</p>}
          </section>
        </div>
        <div className="review-grid">
          <aside className="panel history">
            <div className="section-title"><Icon name="history" /><h2>Scan history</h2></div>
            {historyError && <p className="error" role="alert">{historyError}</p>}
            {!history.length && !historyError && <p className="meta">No scans yet.</p>}
            <ul>{history.map(item => (
              <li key={item.scan_id}><button type="button" className="history-item" aria-current={selected === item.scan_id ? 'true' : undefined} onClick={() => { setSelected(item.scan_id); setResultError(''); }}>
                <span className="history-name">{item.filename}</span>
                <span className="history-meta"><time dateTime={item.created_at}>{new Date(item.created_at).toLocaleDateString()}</time><Status value={item.status}>{statuses[item.status]}</Status></span>
              </button></li>
            ))}</ul>
          </aside>
          <section className="panel review">
            <div className="section-title"><Icon name="file" /><h2>Scan results</h2></div>
            {resultError && <p className="error" role="alert">{resultError}</p>}
            {selected && !selectedScan && !resultError ? <p className="meta" role="status">Loading scan…</p> : <ScanResult scan={selectedScan} />}
          </section>
        </div>
      </main>
    </>
  );
}

createRoot(document.getElementById('root')).render(<App />);
