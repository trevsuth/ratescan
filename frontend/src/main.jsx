import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import './styles.css';
import { api, usePoll } from './api.js';
import { Benchmark } from './benchmark.jsx';
import { PdfParserSelect, parserLabel } from './pdf-parser.jsx';
import { CommoditySelect, commodityLabel } from './commodity.jsx';

const active = new Set(['queued', 'reading', 'mapping', 'extracting']);
const statuses = {
  queued: 'Queued', reading: 'Reading PDF', mapping: 'Mapping schedules', extracting: 'Extracting',
  completed: 'Complete', stopped: 'Stopped', partial: 'Completed with issues', failed: 'Failed',
};
const modelLabels = {
  ready: 'Ready', missing: 'Download required', pulling: 'Downloading',
  failed: 'Download failed', unavailable: 'Offline',
};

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

function LegacyTiers({ tiers }) {
  function describe(value) {
    if (Array.isArray(value)) return value.map(describe).join(', ');
    if (value && typeof value === 'object') {
      return Object.entries(value).map(([key, item]) => `${key.replaceAll('_', ' ')}: ${describe(item)}`).join(' · ');
    }
    return String(value ?? '—');
  }
  return <details><summary>Rate details</summary><ul>{tiers.map((tier, i) => <li key={i}>{describe(tier)}</li>)}</ul></details>;
}

const months = Array.from({ length: 12 }, (_, index) => new Intl.DateTimeFormat('en', {
  month: 'short', timeZone: 'UTC',
}).format(new Date(Date.UTC(2020, index, 1))));

function PeriodTable({ periods, charges, jump }) {
  if (!periods?.length) return null;
  return <div className="table-wrap"><table>
    <caption>Time-of-use and seasonal periods</caption>
    <thead><tr><th>Period</th><th>Season</th><th>Days</th><th>Hours</th><th>Charges</th><th>Source</th></tr></thead>
    <tbody>{periods.flatMap((period, index) => (period.windows.length ? period.windows : [{}]).map((window, j) => (
      <tr key={`${index}-${j}`}>
        <td>{period.name}</td><td>{window.season || '—'}
          {window.season_start && window.season_end
            ? <small>{window.season_start} through {window.season_end}</small>
            : window.months?.length > 0 && <small>{window.months.map(month => months[month - 1]).join(', ')}</small>}
        </td>
        <td>{window.days?.join(', ') || '—'}{window.holiday_rule && <small>{window.holiday_rule}</small>}</td>
        <td>{window.start || '—'}–{window.end || '—'}{window.timezone && <small>{window.timezone}</small>}</td>
        <td>{charges.filter(charge => charge.applicability?.periods?.some(name => name.toLowerCase() === period.name.toLowerCase()))
          .map((charge, i) => <small key={i}>{charge.value ?? '—'} {charge.unit || ''}{charge.applicability.phase && ` · ${charge.applicability.phase}-phase`}</small>)}</td>
        <td>{window.source && <button type="button" className="text-button" onClick={() => jump(window.source.page)}>Page {window.source.page}</button>}</td>
      </tr>
    )))}</tbody>
  </table></div>;
}

function ReviewControls({ schedule, scanId, reload }) {
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const route = `/scans/${scanId}/revisions/${schedule.revision_id}`;

  async function save(action, method, data) {
    setSaving(true);
    setError('');
    try {
      await api(route + '/' + action, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });
      await reload();
    } catch (error) {
      setError(error.message);
    } finally {
      setSaving(false);
    }
  }

  return <div className="review-controls">
    <label><input type="checkbox" checked={schedule.review?.approved ?? false} disabled={saving}
      onChange={event => { void save('review', 'PUT', { approved: event.target.checked }); }} /> I reviewed and approve this revision</label>
    {schedule.review?.approved && <small>Approved {new Date(schedule.review.at).toLocaleString()}</small>}
    {schedule.correction && <p>Correction recorded: {schedule.correction.reason}</p>}
    {error && <p className="error" role="alert">{error}</p>}
  </div>;
}

function ChargeEditor({ charge, index, periods, route, reload, close }) {
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  async function save(event) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const optionalText = name => String(fields.get(name)).trim() || null;
    const amount = fields.get('value');
    const phase = fields.get('phase');
    const data = {
      index,
      type: optionalText('type'),
      value: amount === '' ? null : Number(amount),
      unit: optionalText('unit'),
      structure: optionalText('structure'),
      phase: phase ? Number(phase) : null,
      notes: optionalText('notes'),
      reason: optionalText('reason'),
    };
    const assigned = charge.applicability?.periods || [];
    const displayed = new Set(periods.map(period => period.name));
    const selected = new Set(fields.getAll('period'));
    if (periods.some(period => selected.has(period.name) !== assigned.includes(period.name))) {
      data.periods = [...selected].filter(name => displayed.has(name));
    }
    setError('');
    setSaving(true);
    try {
      await api(route, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });
      await reload();
      close();
    } catch (problem) {
      setError(problem.message);
    } finally {
      setSaving(false);
    }
  }

  return <form className="correction-form charge-editor" onSubmit={event => { void save(event); }}>
    <h4>Edit charge {index + 1}</h4>
    <div className="charge-fields">
      <label>Charge type <input name="type" defaultValue={charge.type} maxLength={100} required /></label>
      <label>Amount <input type="number" name="value" defaultValue={charge.value ?? ''} step="any" /></label>
      <label>Unit <input name="unit" defaultValue={charge.unit ?? ''} maxLength={100} /></label>
      <label>Structure <input name="structure" defaultValue={charge.structure ?? ''} maxLength={100} /></label>
      <label>Phase <select name="phase" defaultValue={charge.applicability?.phase ?? ''}>
        <option value="">Unspecified</option><option value="1">Single-phase</option><option value="3">Three-phase</option>
      </select></label>
    </div>
    {periods.length > 0 && <fieldset className="period-options">
      <legend>Applicable periods</legend>
      {periods.map((period, i) => <label key={i}><input type="checkbox" name="period" value={period.name}
        defaultChecked={charge.applicability?.periods?.includes(period.name)} /> {period.name}</label>)}
    </fieldset>}
    <label>Notes <textarea name="notes" defaultValue={charge.notes ?? ''} maxLength={2000} rows={2} /></label>
    <label>Reason for this correction <input name="reason" maxLength={500} required /></label>
    {error && <p className="error" role="alert">{error}</p>}
    <div className="action-row">
      <button type="submit" disabled={saving}>{saving ? 'Saving…' : 'Save new revision'}</button>
      <button type="button" className="secondary" disabled={saving} onClick={close}>Cancel</button>
    </div>
  </form>;
}

function Schedule({ schedule, scanId, jump, reload }) {
  const [editIndex, setEditIndex] = useState(null);
  return (
    <article className="schedule">
      <div className="schedule-head">
        <h4>{schedule.schedule_name}</h4>
        {schedule.schedule_code && <span className="code">{schedule.schedule_code}</span>}
        {schedule.service_phase && <span>{schedule.service_phase}-phase service</span>}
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
          <thead><tr><th>Charge</th><th>Value</th><th>Unit</th><th>Details</th><th>Actions</th></tr></thead>
          <tbody>{schedule.charges.map((charge, index) => (
            <tr key={index}>
              <td>{charge.type}</td><td>{charge.value ?? '—'}</td><td>{charge.unit ?? '—'}</td>
              <td>
                {[charge.applicability?.phase && `${charge.applicability.phase}-phase`, charge.applicability?.periods?.join(", "), charge.structure, charge.notes].filter(Boolean).join(' · ') || '—'}
                {charge.tiers?.length > 0 && <LegacyTiers tiers={charge.tiers} />}
              </td>
              <td><button type="button" className="text-button" aria-label={`Edit charge ${index + 1}`}
                aria-expanded={editIndex === index} onClick={() => setEditIndex(editIndex === index ? null : index)}>Edit</button></td>
            </tr>
          ))}</tbody>
        </table></div>
      )}
      {editIndex !== null && <ChargeEditor key={editIndex} charge={schedule.charges[editIndex]} index={editIndex} periods={schedule.periods || []}
        route={`/scans/${scanId}/revisions/${schedule.revision_id}/correct`} reload={reload} close={() => setEditIndex(null)} />}
      <PeriodTable periods={schedule.periods} charges={schedule.charges} jump={jump} />
      {schedule.validation && <details className="citations">
        <summary>Automated validation · {({passed: 'Passed', issues: 'Issues found', skipped: 'Skipped'})[schedule.validation.status]}</summary>
        {schedule.validation.issues.length > 0 && <ul>{schedule.validation.issues.map((issue, i) => <li key={i}>{issue}</li>)}</ul>}
      </details>}
      <details className="citations">
        <summary>Source citations ({schedule.citations.length})</summary>
        {schedule.citations.map((cite, index) => (
          <blockquote key={index}><small><button type="button" className="text-button" onClick={() => jump(cite.page)}>Page {cite.page}</button> · {cite.field}</small><div>{cite.snippet}</div></blockquote>
        ))}
      </details>
      {schedule.revision_id && <ReviewControls key={schedule.revision_id} schedule={schedule} scanId={scanId} reload={reload} />}
    </article>
  );
}

function ScanResult({ scan, reload, onRetry, onDelete, canRetry, validate }) {
  const [page, setPage] = useState(null);
  const [selection, setSelection] = useState('');
  const [retryError, setRetryError] = useState('');
  const [retrying, setRetrying] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState('');
  const [stopping, setStopping] = useState(false);
  const [stopError, setStopError] = useState('');
  if (!scan) return <div className="empty"><Icon name="file" size={30} /><h3>No scan selected</h3><p>Upload a rate book or select a scan from history.</p></div>;
  const running = active.has(scan.status);
  const results = scan.results || [];
  const schedules = results.flatMap(batch => (batch.schedules || []).map((schedule, index) => ({
    batch, schedule, key: `${batch.page_start}-${index}`,
  })));
  const current = schedules.find(item => item.key === selection) ?? schedules[0];
  const pdfPage = page ?? current?.batch.page_start ?? 1;
  const pdf = `/api/v1/scans/${scan.scan_id}/pdf#page=${pdfPage}`;
  const unresolved = scan.document_map?.filter(section => section.kind === 'unresolved') || [];

  async function retry(section) {
    setRetrying(true);
    setRetryError('');
    try {
      const query = new URLSearchParams({ page_start: section.page_start, validate });
      if (section.split_by_schedule) query.set('schedule_code', section.code);
      const result = await api(`/scans/${scan.scan_id}/retry?${query}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
      });
      onRetry(result.scan_id);
    } catch (error) {
      setRetryError(error.message);
    } finally {
      setRetrying(false);
    }
  }

  async function stopScan() {
    setStopping(true);
    setStopError('');
    try {
      await api(`/scans/${scan.scan_id}/stop`, { method: 'POST' });
      await reload();
    } catch (error) {
      setStopError(error.message);
    } finally {
      setStopping(false);
    }
  }

  async function removeScan() {
    setDeleting(true);
    setDeleteError('');
    try {
      await api(`/scans/${scan.scan_id}`, { method: 'DELETE' });
      onDelete(scan.scan_id);
    } catch (error) {
      setDeleteError(error.message);
      setDeleting(false);
    }
  }

  return (
    <div className="scan-result">
      <div className="section-title"><h3>{scan.filename}</h3><Status value={scan.status}>{statuses[scan.status]}</Status></div>
      <p className="meta">PDF parser · {parserLabel(scan.parser)} · {commodityLabel(scan.commodity)}</p>
      <p className="meta">{scan.model} · {new Date(scan.created_at).toLocaleString()}{scan.parent_scan_id && ' · Range retry'}</p>
      {!running && !confirmDelete && <button type="button" className="text-button danger-text"
        onClick={() => setConfirmDelete(true)}>Delete scan</button>}
      {confirmDelete && <div className="delete-confirm">
        <p>Delete this scan and its results, corrections, and approvals permanently?</p>
        <div className="action-row">
          <button type="button" className="danger-button" disabled={deleting}
            onClick={() => { void removeScan(); }}>{deleting ? 'Deleting…' : 'Delete permanently'}</button>
          <button type="button" className="secondary" disabled={deleting}
            onClick={() => { setConfirmDelete(false); setDeleteError(''); }}>Cancel</button>
        </div>
        {deleteError && <p className="error" role="alert">{deleteError}</p>}
      </div>}
      {stopError && <p className="error" role="alert">{stopError}</p>}
      {scan.status === 'stopped' && <p>Scan stopped. Completed schedule results are available below.</p>}
      {running && <div className="scan-progress" role="status">
        <p>{scan.total ? `${scan.completed} of ${scan.total} mapped excerpts processed` : statuses[scan.status]}</p>
        <button type="button" className="secondary" disabled={stopping}
          onClick={() => { void stopScan(); }}>{stopping ? 'Stopping…' : 'Stop scan'}</button>
        <progress max={scan.total || 1} value={scan.total ? scan.completed : undefined} aria-label="Scan progress" />
        {scan.page_start && <p className="meta">Processing PDF pages {scan.page_start}–{scan.page_end}</p>}
      </div>}
      {scan.error && <p className="error" role="alert">{scan.error}</p>}
      {scan.document_map && <details className="document-map">
        <summary>Document map · {scan.parent_scan_id ? 'Selected range' : `${scan.page_count} pages`}{unresolved.length > 0 && ` · ${unresolved.length} unresolved ranges`}</summary>
        <div className="table-wrap"><table>
          <thead><tr><th>PDF pages</th><th>Classification</th><th>Action</th></tr></thead>
          <tbody>{scan.document_map.map(section => <tr key={`${section.page_start}:${section.code || ''}`}>
            <td><button type="button" className="text-button" onClick={() => setPage(section.page_start)}>{section.page_start}–{section.page_end}</button></td>
            <td>{section.kind === 'schedule' ? [section.code, section.index_start && 'Index matched'].filter(Boolean).join(' · ') : section.kind === 'non_schedule' ? section.boundary_note || 'Non-schedule' : ['Unresolved', section.code, section.headings?.join(', '), section.boundary_note].filter(Boolean).join(' · ')}</td>
            <td>{section.kind !== 'non_schedule' && scan.source_id && <button type="button" className="text-button" disabled={!canRetry || running || retrying}
              onClick={() => { void retry(section); }}>{section.split_by_schedule ? 'Retry schedule' : 'Retry range'}</button>}</td>
          </tr>)}</tbody>
        </table></div>
      </details>}
      {scan.coverage_validation?.issues?.length > 0 && <details className="document-map">
        <summary>Document validation · Issues found</summary>
        <ul>{scan.coverage_validation.issues.map(issue => <li key={issue}>{issue}</li>)}</ul>
      </details>}
      {retryError && <p className="error" role="alert">{retryError}</p>}
      {results.filter(batch => batch.error).map(batch => <p key={`${batch.page_start}:${batch.schedule_code || ''}`} className="error">{batch.schedule_code && `Schedule ${batch.schedule_code} · `}Pages {batch.page_start}–{batch.page_end} · {batch.error}</p>)}
      <div className="comparison">
        <section className="pdf-pane">
          <div className="section-title"><h3>Source PDF</h3>{scan.source_id && <a href={pdf} target="_blank" rel="noreferrer">Open PDF</a>}</div>
          {scan.source_id ? <>
            <form className="pdf-page-controls" onSubmit={event => {
              event.preventDefault();
              const value = new FormData(event.currentTarget).get('page');
              setPage(Number(value));
            }}>
              <label>PDF page <input key={pdfPage} type="number" name="page" min={1} max={scan.page_count} step={1} defaultValue={pdfPage} required /></label>
              {scan.page_count && <span className="meta">of {scan.page_count}</span>}
              <button type="submit" className="secondary">Go to page</button>
            </form>
            <iframe key={pdf} src={pdf} title={`Source PDF at page ${pdfPage}`} />
          </> : <p className="meta">The original PDF was not retained for this scan.</p>}
        </section>
        <section className="parsed-pane">
          <label className="schedule-selector">Parsed schedule
            <select value={current?.key || ''} disabled={!schedules.length} onChange={event => { setSelection(event.target.value); setPage(null); }}>
              {!schedules.length && <option value="">No schedules yet</option>}
              {schedules.map(item => <option key={item.key} value={item.key}>{item.schedule.schedule_name} · pp. {item.batch.page_start}–{item.batch.page_end}</option>)}
            </select>
          </label>
          {current && <Schedule key={current.schedule.revision_id} schedule={current.schedule} scanId={scan.scan_id} jump={setPage} reload={reload} />}
        </section>
      </div>
      {scan.revision_history?.length > 0 && <details className="document-map">
        <summary>Previous schedule revisions ({scan.revision_history.length})</summary>
        {scan.revision_history.map(schedule => <article key={schedule.revision_id} className="schedule">
          <h4>{schedule.schedule_name}</h4>
          <p>{schedule.review?.approved ? 'Previously approved' : 'Unapproved revision'}</p>
          <ul>{schedule.charges.map((charge, index) => <li key={index}>{charge.type} · {charge.value ?? '—'} {charge.unit || ''}</li>)}</ul>
        </article>)}
      </details>}
    </div>
  );
}

export function App() {
  const [model, setModel] = useState(null);
  const [catalog, setCatalog] = useState(null);
  const [catalogError, setCatalogError] = useState('');
  const [modelChoice, setModelChoice] = useState('');
  const [tab, setTab] = useState('scan');
  const [history, setHistory] = useState([]);
  const [historyVersion, refreshHistory] = useState(0);
  const [selected, setSelected] = useState(null);
  const [scan, setScan] = useState(null);
  const [file, setFile] = useState(null);
  const [parser, setParser] = useState('docling');
  const [commodity, setCommodity] = useState('all');
  const [validate, setValidate] = useState(true);
  const [modelError, setModelError] = useState('');
  const [scanError, setScanError] = useState('');
  const [historyError, setHistoryError] = useState('');
  const [resultError, setResultError] = useState('');
  const [starting, setStarting] = useState(false);
  const [pulling, setPulling] = useState(false);

  usePoll(() => api('/model'), 'model', 2000, value => { setModel(value); setModelError(''); }, setModelError);
  usePoll(() => api('/models'), tab === 'scan' ? 'scan-models' : null, 2000,
    value => { setCatalog(value); setCatalogError(''); }, setCatalogError);
  const installed = catalog?.models ?? [];
  const selectedModel = installed.includes(modelChoice) ? modelChoice
    : installed.includes(model?.model) ? model.model : installed[0] || '';
  const downloading = model?.status === 'pulling' || catalog?.download?.status === 'pulling';
  usePoll(() => api('/scans'), historyVersion, 3000, rows => {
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
    if (!file || !selectedModel || starting) return;
    setStarting(true);
    setScanError('');
    try {
      const query = new URLSearchParams({ filename: file.name, validate, model: selectedModel, parser, commodity });
      const { scan_id } = await api(`/scans?${query}`, {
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
        <nav className="workbench-tabs" aria-label="Workbench">
          <button type="button" aria-current={tab === 'scan' ? 'page' : undefined} onClick={() => setTab('scan')}>Scans</button>
          <button type="button" aria-current={tab === 'models' ? 'page' : undefined} onClick={() => setTab('models')}>Model Administration</button>
        </nav>
        {tab === 'models' ? <Benchmark scanRunning={scanRunning} /> : <>
        <div className="intro"><h1>Rate book scanner</h1><p>Extract utility rates from a tariff PDF and review the charges and source citations.</p></div>
        <div className="setup-grid">
          <section className="panel setup">
            <div className="section-title"><span className="section-icon"><Icon name="model" /></span><h2>Extraction model</h2>{selectedModel ? <Status value="ready">Ready</Status> : model && <Status value={model.status}>{modelLabels[model.status]}</Status>}</div>
            <label className="model-select">Installed model
              <select value={selectedModel} onChange={event => setModelChoice(event.target.value)}>
                {!selectedModel && <option value="">{catalog ? 'No models installed' : 'Checking Ollama…'}</option>}
                {installed.map(name => <option key={name}>{name}</option>)}
              </select>
            </label>
            {!installed.length && <p className="meta">Manage downloads in Model Administration.</p>}
            {catalogError && !modelError && <p className="error" role="alert">{catalogError}</p>}
            {!installed.length && model?.model && <p className="meta">Default model · {model.model}</p>}
            {model?.status === 'pulling' && <div role="status"><progress aria-label="Model layer download progress" max={model.total || 1} value={model.total ? model.completed : undefined} /><p className="meta download-message">{model.total ? `Downloading model layer · ${Math.floor((model.completed || 0) / model.total * 100)}%` : model.message}</p></div>}
            {model?.status !== 'pulling' && model?.message && <p className="meta">{model.message}</p>}
            {modelError && <p className="error" role="alert">{modelError}</p>}
            {!installed.length && ['missing', 'failed'].includes(model?.status) && <button type="button" className="secondary" onClick={pull} disabled={pulling || downloading || scanRunning || model?.comparing}><Icon name="model" size={18} />{pulling ? 'Starting download…' : 'Download model'}</button>}
          </section>
          <section className="panel setup">
            <div className="section-title"><span className="section-icon"><Icon name="upload" /></span><h2>Upload rate book</h2></div>
            <form onSubmit={submit}>
              <label className="file-picker"><Icon name="file" size={18} /><span>{file?.name || 'Choose a PDF'}</span><input aria-label="Choose a rate book PDF" type="file" accept=".pdf,application/pdf" onChange={chooseFile} /></label>
              <PdfParserSelect value={parser} onChange={setParser} />
              <CommoditySelect value={commodity} onChange={setCommodity} />
              <label className="validation-option"><input type="checkbox" checked={validate} onChange={event => setValidate(event.target.checked)} /> Validate extraction</label>
              <div className="form-actions"><p className="meta">Text-based PDF, up to 30 MB and 500 pages.</p><button type="submit" disabled={!file || !selectedModel || downloading || scanRunning || model?.comparing || starting}>{starting ? 'Uploading…' : scanRunning ? 'Scan running' : model?.comparing ? 'Comparison running' : 'Run scan'}</button></div>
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
            {selected && !selectedScan && !resultError ? <p className="meta" role="status">Loading scan…</p> : <ScanResult key={selectedScan?.scan_id} scan={selectedScan} validate={validate}
              onDelete={id => {
                setHistory(rows => rows.filter(row => row.scan_id !== id));
                setSelected(current => current === id ? null : current);
                refreshHistory(version => version + 1);
              }}
              canRetry={!scanRunning && !model?.comparing && !downloading && installed.includes(selectedScan?.model || model?.model)} onRetry={setSelected}
              reload={async () => { setScan(await api(`/scans/${selected}`)); }} />}
          </section>
        </div>
        </>}
      </main>
    </>
  );
}

const root = document.getElementById('root');
if (root) createRoot(root).render(<App />);
