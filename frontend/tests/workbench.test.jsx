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
