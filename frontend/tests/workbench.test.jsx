import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { App } from '../src/main.jsx';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function makeScan() {
  return {
    scan_id: 'sample',
    filename: 'Example tariff.pdf',
    created_at: '2026-11-28T12:00:00Z',
    status: 'completed',
    model: 'test-model',
    results: [{
      page_start: 1,
      page_end: 2,
      schedules: [{
        revision_id: 'original',
        schedule_name: 'General Service',
        eligibility: { summary: 'Commercial service', rules: {} },
        periods: [{ name: 'Peak', windows: [] }],
        charges: [{
          type: 'demand', value: 2, unit: '$/kW', structure: 'tou',
          applicability: { phase: 1, periods: ['Peak'] }, notes: 'Extracted amount',
        }],
        review: { approved: true, at: '2026-11-28T12:00:00Z' },
        citations: [],
      }],
    }],
  };
}

function mockServer({ editFailure = null, deleteFailure = null } = {}) {
  let scan = makeScan();
  const fetch = vi.fn(async (url, options) => {
    if (url === '/api/v1/model') {
      return Response.json({ model: 'test-model', status: 'ready' });
    }
    if (url === '/api/v1/models') return Response.json({ models: ['test-model'] });
    if (url === '/api/v1/scans') {
      return Response.json(scan ? [scan] : []);
    }
    if (url.endsWith('/correct')) {
      if (editFailure) return Response.json(editFailure, { status: 422 });
      const change = JSON.parse(options.body);
      const schedule = scan.results[0].schedules[0];
      schedule.revision_id = 'corrected';
      schedule.review = null;
      schedule.correction = { reason: change.reason };
      const charge = schedule.charges[change.index];
      charge.value = change.value;
      charge.unit = change.unit;
      return Response.json(schedule);
    }
    if (url === '/api/v1/scans/sample' && options?.method === 'DELETE') {
      if (deleteFailure) return Response.json(deleteFailure, { status: 409 });
      scan = null;
      return new Response(null, { status: 204 });
    }
    if (url === '/api/v1/scans/sample' && scan) {
      return Response.json(scan);
    }
    throw new Error(`Unexpected request: ${url}`);
  });
  vi.stubGlobal('fetch', fetch);
  return fetch;
}

async function openEditor() {
  render(<App />);
  fireEvent.click(await screen.findByRole('button', { name: 'Edit charge 1' }));
}

describe('charge corrections', () => {
  it('edits a populated line and reloads the new unapproved revision', async () => {
    const fetch = mockServer();
    await openEditor();

    expect(screen.getByLabelText('Amount').value).toBe('2');
    expect(screen.getByLabelText('Phase').value).toBe('1');
    expect(screen.getByRole('checkbox', { name: 'Peak' }).checked).toBe(true);
    fireEvent.change(screen.getByLabelText('Amount'), { target: { value: '3.5' } });
    fireEvent.change(screen.getByLabelText('Unit'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Phase'), { target: { value: '3' } });
    fireEvent.click(screen.getByRole('checkbox', { name: 'Peak' }));
    fireEvent.change(screen.getByLabelText('Reason for this correction'), { target: { value: 'Corrected against source' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save new revision' }));

    await screen.findByText('Correction recorded: Corrected against source');
    expect(screen.getByRole('checkbox', { name: /approve this revision/ }).checked).toBe(false);
    expect(screen.queryByLabelText('Amount')).toBeNull();
    const [, request] = fetch.mock.calls.find(([url]) => url.endsWith('/correct'));
    expect(JSON.parse(request.body)).toEqual({
      index: 0, type: 'demand', value: 3.5, unit: null, structure: 'tou',
      phase: 3, notes: 'Extracted amount', reason: 'Corrected against source', periods: [],
    });
  });

  it('leaves untouched periods out of the request and shows a rejected edit', async () => {
    const fetch = mockServer({ editFailure: { detail: [{ msg: 'Correction rejected' }] } });
    await openEditor();
    fireEvent.change(screen.getByLabelText('Amount'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Phase'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Reason for this correction'), { target: { value: 'Nothing listed' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save new revision' }));

    expect((await screen.findByRole('alert')).textContent).toBe('Correction rejected');
    const [, request] = fetch.mock.calls.find(([url]) => url.endsWith('/correct'));
    const data = JSON.parse(request.body);
    expect(data).toMatchObject({ value: null, phase: null });
    expect(data).not.toHaveProperty('periods');
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByLabelText('Amount')).toBeNull();
  });
});

describe('scan deletion', () => {
  it('requires confirmation and refreshes the history after deletion', async () => {
    const fetch = mockServer();
    render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: 'Delete scan' }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(fetch.mock.calls.some(([, options]) => options?.method === 'DELETE')).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Delete scan' }));
    fireEvent.click(screen.getByRole('button', { name: 'Delete permanently' }));
    await screen.findByText('No scans yet.');
    expect(screen.queryByRole('button', { name: /Example tariff/ })).toBeNull();
  });

  it('keeps the scan selected when the API rejects deletion', async () => {
    mockServer({ deleteFailure: { detail: 'Wait for the scan to finish.' } });
    render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: 'Delete scan' }));
    fireEvent.click(screen.getByRole('button', { name: 'Delete permanently' }));

    expect((await screen.findByRole('alert')).textContent).toBe('Wait for the scan to finish.');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Delete permanently' }).disabled).toBe(false));
    expect(screen.getByRole('button', { name: /Example tariff/ })).toBeTruthy();
  });
});

it('stops the active scan and keeps its saved schedule visible', async () => {
  const scan = makeScan();
  scan.status = 'extracting';
  scan.total = 3;
  scan.completed = 1;
  const fetch = vi.fn(async (url, options) => {
    if (url === '/api/v1/model') return Response.json({ model: 'test-model', status: 'ready' });
    if (url === '/api/v1/scans') return Response.json([scan]);
    if (url === '/api/v1/scans/sample/stop' && options.method === 'POST') scan.status = 'stopped';
    return Response.json(scan);
  });
  vi.stubGlobal('fetch', fetch);
  render(<App />);
  fireEvent.click(await screen.findByRole('button', { name: 'Stop scan' }));
  await screen.findByText(/Scan stopped. Completed schedule results/);
  expect(screen.getByRole('heading', { name: 'General Service' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Stop scan' })).toBeNull();
});

it('downloads a model, limits a comparison to four, and shows results and findings', async () => {
  const models = ['a:latest', 'b:latest', 'c:latest', 'd:latest', 'e:latest'];
  const comparison = {
    benchmark_id: 'test', filename: 'tariff.pdf', status: 'running',
    models: models.slice(0, 4), created_at: '2026-11-28T12:00:00Z',
    runs: [{
      model: models[0], status: 'partial', elapsed_seconds: 2.5, processed: 2, planned: 2,
      extraction_issues: 1, validation_issues: 2, unresolved_ranges: 1,
      schedules: 2, charges: 4, findings: [{ pages: '1–2', message: 'Missing charge citation' }],
    }],
  };
  let started = false;
  const fetch = vi.fn(async (url, options) => {
    if (url === '/api/v1/model') return Response.json({ model: 'test-model', status: 'ready' });
    if (url === '/api/v1/scans') return Response.json([]);
    if (url === '/api/v1/models') return Response.json({ models, download: { status: 'idle' } });
    if (url === '/api/v1/models/pull') {
      expect(JSON.parse(options.body)).toEqual({ model: 'new:3b' });
      return Response.json({ model: 'new:3b', status: 'pulling', message: 'Downloading' });
    }
    if (url === '/api/v1/benchmarks') return Response.json(started ? [comparison] : []);
    if (url.startsWith('/api/v1/benchmarks?')) {
      expect(options.body.name).toBe('tariff.pdf');
      const query = new URLSearchParams(url.split('?')[1]);
      expect(query.getAll('model')).toEqual(models.slice(0, 4));
      started = true;
      return Response.json({ benchmark_id: 'test' });
    }
    if (url.endsWith('/stop')) {
      comparison.status = 'stopped';
      return new Response(null, { status: 204 });
    }
    return Response.json(comparison);
  });

  vi.stubGlobal('fetch', fetch);
  render(<App />);
  fireEvent.click(screen.getByRole('button', { name: 'Model Administration' }));
  await screen.findByRole('checkbox', { name: models[0] });
  for (const model of models.slice(0, 4)) {
    fireEvent.click(screen.getByRole('checkbox', { name: model }));
  }
  expect(screen.getByRole('checkbox', { name: models[4] }).disabled).toBe(true);
  fireEvent.change(screen.getByLabelText('Model name or tag'), { target: { value: 'new:3b' } });
  fireEvent.click(screen.getByRole('button', { name: 'Download model' }));
  await screen.findByText('new:3b · Downloading');
  fireEvent.change(screen.getByLabelText('Comparison PDF'), {
    target: { files: [new File(['%PDF-'], 'tariff.pdf', { type: 'application/pdf' })] },
  });
  const start = screen.getByRole('button', { name: 'Run comparison' });
  await waitFor(() => expect(start.disabled).toBe(false), { timeout: 3000 });
  fireEvent.click(start);
  await screen.findByText('2.50 s');
  expect(screen.getByText(/Missing charge citation/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Stop comparison' }));
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Stop comparison' })).toBeNull());
});

it('jumps to a numbered PDF page and rejects out-of-range pages', async () => {
  const scan = makeScan();
  scan.source_id = 'sample';
  scan.page_count = 6;
  vi.stubGlobal('fetch', vi.fn(async url => {
    if (url === '/api/v1/model') return Response.json({ model: 'test-model', status: 'ready' });
    if (url === '/api/v1/scans') return Response.json([scan]);
    return Response.json(scan);
  }));

  render(<App />);
  const page = await screen.findByRole('spinbutton', { name: 'PDF page' });
  const jump = screen.getByRole('button', { name: 'Go to page' });
  fireEvent.change(page, { target: { value: '7' } });
  expect(page.checkValidity()).toBe(false);
  fireEvent.click(jump);
  expect(screen.getByTitle('Source PDF at page 1')).toBeTruthy();

  fireEvent.change(page, { target: { value: '4' } });
  fireEvent.click(jump);
  expect(screen.getByTitle('Source PDF at page 4').getAttribute('src')).toBe('/api/v1/scans/sample/pdf#page=4');
});

it('uploads a PDF after selecting the validation option and blocks oversized input', async () => {
  const scan = makeScan();
  const fetch = vi.fn(async (url, options) => {
    if (url === '/api/v1/model') return Response.json({ model: 'default:7b', status: 'missing' });
    if (url === '/api/v1/models') return Response.json({ models: ['fixture', 'other:3b'] });
    if (url === '/api/v1/scans') return Response.json([]);
    if (url.startsWith('/api/v1/scans?')) {
      expect(url).toContain('validate=false');
      expect(new URL(url, 'http://localhost').searchParams.get('model')).toBe('other:3b');
      expect(options.body.name).toBe('rates.pdf');
      return Response.json({ scan_id: 'sample' });
    }
    return Response.json(scan);
  });
  vi.stubGlobal('fetch', fetch);
  render(<App />);
  await screen.findByRole('option', { name: 'other:3b' });
  fireEvent.change(screen.getByLabelText('Installed model'), { target: { value: 'other:3b' } });
  const input = screen.getByLabelText('Choose a rate book PDF');
  const oversized = new File(['large'], 'large.pdf');
  Object.defineProperty(oversized, 'size', { value: 31 * 1024 * 1024 });
  fireEvent.change(input, { target: { files: [oversized] } });
  expect(screen.getByRole('alert').textContent).toMatch(/30 MB/);
  expect(screen.getByRole('button', { name: 'Run scan' }).disabled).toBe(true);

  fireEvent.change(input, { target: { files: [new File(['%PDF-'], 'rates.pdf')] } });
  fireEvent.click(screen.getByRole('checkbox', { name: 'Validate extraction' }));
  fireEvent.click(screen.getByRole('button', { name: 'Run scan' }));
  expect(await screen.findByRole('heading', { name: 'General Service' })).toBeTruthy();
});

it.each([
  [{ model: 'fixture', status: 'pulling', total: 100, completed: 60 }, 'Downloading model layer · 60%'],
  [{ model: 'fixture', status: 'pulling', message: 'Resolving manifest' }, 'Resolving manifest'],
  [{ detail: 'Ollama is offline' }, 'Ollama is offline'],
])('shows the outcome of requesting the extraction model (%s)', async (response, message) => {
  vi.stubGlobal('fetch', vi.fn(async url => {
    if (url === '/api/v1/model') return Response.json({ model: 'fixture', status: 'missing', message: 'Install this model' });
    if (url === '/api/v1/model/pull') return Response.json(response, { status: response.detail ? 503 : 202 });
    return Response.json([]);
  }));
  render(<App />);
  fireEvent.click(await screen.findByRole('button', { name: 'Download model' }));
  expect(await screen.findByText(message)).toBeTruthy();
});

it('navigates source evidence, reviews a TOU schedule, and retries a range', async () => {
  const scan = makeScan();
  const schedule = scan.results[0].schedules[0];
  scan.source_id = 'sample';
  scan.page_count = 8;
  scan.document_map = [
    { kind: 'non_schedule', page_start: 1, page_end: 1 },
    { kind: 'schedule', page_start: 2, page_end: 4, code: 'GS', index_start: true },
    { kind: 'unresolved', page_start: 5, page_end: 8, headings: ['GS', 'RS'], boundary_note: 'Ambiguous' },
  ];
  scan.coverage_validation = { issues: ['Pages 5–8 unresolved'] };
  scan.revision_history = [{ ...schedule, revision_id: 'past' }];
  schedule.schedule_code = 'GS';
  schedule.service_phase = 1;
  schedule.customer_class = 'Commercial';
  schedule.effective_date = '2026-01-01';
  schedule.eligibility = {
    summary: 'Local service', exclusions: 'Wholesale', rules: { demand_kw_max: 10, metering: null },
  };
  schedule.charges[0].tiers = [{ bounds_kw: [1, null] }];
  schedule.validation = { status: 'issues', issues: ['Check amount'] };
  schedule.citations = [{ page: 4, field: 'charges[0].value', snippet: 'Demand is $2' }];
  schedule.periods = [{
    name: 'Peak',
    windows: [
      { season: 'Summer', season_start: '04-01', season_end: '10-31', source: { page: 3 }, days: ['Mon'], start: '13:00', end: '17:00', timezone: 'EST', holiday_rule: 'Weekday holiday' },
      { season: 'Winter', months: [11, 12, 1, 2, 3] },
    ],
  }];
  scan.results.push({
    page_start: 5, page_end: 8, error: 'Unreadable table',
    schedules: [{ ...schedule, revision_id: 'residential', schedule_name: 'Residential' }],
  });
  const fetch = vi.fn(async (url, options) => {
    if (url === '/api/v1/model') return Response.json({ model: 'fixture', status: 'ready' });
    if (url === '/api/v1/models') return Response.json({ models: [scan.model] });
    if (url === '/api/v1/scans') return Response.json([scan]);
    if (url.endsWith('/review')) {
      schedule.review = { approved: JSON.parse(options.body).approved };
      return Response.json(schedule.review);
    }
    if (url.includes('/retry?')) {
      expect(url).toContain('page_start=2');
      return Response.json({ scan_id: 'retry' });
    }
    if (url === '/api/v1/scans/retry') return Response.json({
      ...scan, scan_id: 'retry', filename: 'Retried tariff.pdf', parent_scan_id: 'sample',
    });
    return Response.json(scan);
  });
  vi.stubGlobal('fetch', fetch);
  render(<App />);
  expect(await screen.findByText('Check amount')).toBeTruthy();
  expect(screen.getByText('04-01 through 10-31')).toBeTruthy();
  expect(screen.getByText('Nov, Dec, Jan, Feb, Mar')).toBeTruthy();
  expect(screen.getByText('bounds kw: 1, —')).toBeTruthy();
  expect(screen.getByText('Previously approved')).toBeTruthy();

  fireEvent.click(screen.getByRole('button', { name: 'Page 3' }));
  expect(screen.getByTitle('Source PDF at page 3')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Page 4' }));
  expect(screen.getByTitle('Source PDF at page 4')).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Parsed schedule'), { target: { value: '5-0' } });
  expect(screen.getByTitle('Source PDF at page 5')).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Parsed schedule'), { target: { value: '1-0' } });
  const approval = screen.getByRole('checkbox', { name: /approve this revision/ });
  fireEvent.click(approval);
  await waitFor(() => expect(approval.checked).toBe(false));
  expect(fetch.mock.calls.some(([url]) => url.endsWith('/review'))).toBe(true);

  fireEvent.click(screen.getByRole('button', { name: '2–4' }));
  expect(screen.getByTitle('Source PDF at page 2')).toBeTruthy();
  fireEvent.click(screen.getAllByRole('button', { name: 'Retry range' })[0]);
  expect(await screen.findByRole('heading', { name: 'Retried tariff.pdf' })).toBeTruthy();
});

it('uploads an optional golden record with the PDF and displays exact matches', async () => {
  const report = {
    benchmark_id: 'golden-run', filename: 'rates.pdf', status: 'completed',
    models: ['one', 'two'], golden_filename: 'verified.json', golden_complete_document: true,
    created_at: '2026-11-28T12:00:00Z',
    runs: [{
      model: 'one', status: 'completed', elapsed_seconds: 10, seconds_per_excerpt: 2.5,
      planned: 4, processed: 4, schedules: 3, schedules_with_findings: 1,
      charge_amounts: 9, cited_charge_amounts: 8,
      reference: {
        schedules_matched: 2, schedules_expected: 4, schedules_reported: 3,
        charges_matched: 7, charges_expected: 11, charges_reported: 9,
      },
    }],
  };
  const fetch = vi.fn(async (url, options) => {
    if (url === '/api/v1/models') return Response.json({ models: ['one', 'two'] });
    if (url === '/api/v1/model') return Response.json({ status: 'ready' });
    if (url === '/api/v1/scans' || url === '/api/v1/benchmarks') return Response.json([]);
    if (url.startsWith('/api/v1/benchmarks?')) {
      expect(options.headers).toBeUndefined();
      expect(options.body.get('pdf').name).toBe('rates.pdf');
      expect(options.body.get('golden').name).toBe('verified.json');
      return Response.json({ benchmark_id: 'golden-run' });
    }
    return Response.json(report);
  });
  vi.stubGlobal('fetch', fetch);
  render(<App />);
  fireEvent.click(screen.getByRole('button', { name: 'Model Administration' }));
  fireEvent.click(await screen.findByRole('checkbox', { name: 'one' }));
  fireEvent.click(screen.getByRole('checkbox', { name: 'two' }));
  fireEvent.change(screen.getByLabelText('Comparison PDF'), {
    target: { files: [new File(['%PDF-'], 'rates.pdf', { type: 'application/pdf' })] },
  });
  const picker = screen.getByLabelText('Golden record (optional)');
  const oversized = new File(['large'], 'large.json');
  Object.defineProperty(oversized, 'size', { value: 1024 * 1024 + 1 });
  const start = screen.getByRole('button', { name: 'Run comparison' });
  fireEvent.change(picker, { target: { files: [oversized] } });
  expect(start.disabled).toBe(true);
  fireEvent.click(screen.getByRole('button', { name: 'Remove golden record' }));
  expect(start.disabled).toBe(false);

  fireEvent.change(picker, {
    target: { files: [new File(['{}'], 'verified.json', { type: 'application/json' })] },
  });
  fireEvent.click(start);
  const table = await screen.findByRole('table', { name: /Golden record matches/ });
  expect(table.textContent).toContain('7 / 11');
  expect(table.textContent).toContain('7 / 9');
  expect(screen.getByText('8 / 9')).toBeTruthy();
  expect(screen.getByText('2.50')).toBeTruthy();
});

it('confirms model removal and removes it from the comparison choices', async () => {
  let models = ['fixture', 'other:3b'];
  const fetch = vi.fn(async (url, options) => {
    if (url === '/api/v1/model') return Response.json({ model: 'fixture', status: 'ready' });
    if (url === '/api/v1/models' && options?.method === 'DELETE') {
      const { model } = JSON.parse(options.body);
      models = models.filter(name => name !== model);
      return new Response(null, { status: 204 });
    }
    if (url === '/api/v1/models') return Response.json({ models });
    return Response.json([]);
  });
  vi.stubGlobal('fetch', fetch);
  vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  render(<App />);
  fireEvent.click(screen.getByRole('button', { name: 'Model Administration' }));
  const remove = await screen.findByRole('button', { name: 'Remove other:3b' });
  fireEvent.click(screen.getByRole('checkbox', { name: 'other:3b' }));
  fireEvent.click(remove);
  expect(fetch.mock.calls.some(([, options]) => options?.method === 'DELETE')).toBe(false);
  fireEvent.click(remove);
  await waitFor(() => expect(screen.queryByRole('checkbox', { name: 'other:3b' })).toBeNull());
  fireEvent.click(screen.getByRole('button', { name: 'Scans' }));
  await screen.findByRole('option', { name: 'fixture' });
  expect(screen.queryByRole('option', { name: 'other:3b' })).toBeNull();
});

it('fills the download form from suggested models without starting a pull', async () => {
  const fetch = vi.fn(async (url, options) => {
    if (url === '/api/v1/models') return Response.json({ models: ['qwen2.5:7b-instruct'] });
    if (url === '/api/v1/models/pull') {
      expect(JSON.parse(options.body)).toEqual({ model: 'llama3.2:3b' });
      return Response.json({ model: 'llama3.2:3b', status: 'pulling', message: 'Downloading' });
    }
    return Response.json([]);
  });
  vi.stubGlobal('fetch', fetch);
  render(<App />);
  fireEvent.click(screen.getByRole('button', { name: 'Model Administration' }));
  const summary = screen.getByText('Suggested models');
  const suggestions = summary.closest('details');
  expect(suggestions.open).toBe(false);
  fireEvent.click(summary);
  expect(suggestions.open).toBe(true);
  await screen.findByText('Installed');
  fireEvent.click(screen.getByRole('button', { name: 'Use tag llama3.2:3b' }));
  expect(screen.getByLabelText('Model name or tag').value).toBe('llama3.2:3b');
  expect(fetch.mock.calls.some(([url]) => url.endsWith('/models/pull'))).toBe(false);
  fireEvent.click(screen.getByRole('button', { name: 'Download model' }));
  await screen.findByText('llama3.2:3b · Downloading');
  fireEvent.click(summary);
  expect(suggestions.open).toBe(false);
});
