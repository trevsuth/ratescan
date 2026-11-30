import React from 'react';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';

import { Pairwise } from '../src/pairwise.jsx';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const comparison = { benchmark_id: 'fixture', models: ['one', 'two', 'third'], golden_filename: 'reference.json' };
const row = {
  id: 'difference', schedule: 'Residential', kind: 'charge', reference_applies: true,
  reference_status: ['matches', 'missing'],
  a: { type: 'customer', value: 1.85, unit: '$/day', phase: 3, periods: [], period_names: [],
    citations: [{ page: 4, snippet: 'Three-phase charge $1.85/day' }] },
  b: null,
  reference: { type: 'customer', value: 1.85, unit: '$/day', phase: 3, periods: [], period_names: [] },
};

it('shows a source-linked difference and confirms a participating judge', async () => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  const fetch = vi.fn(async (url, options) => {
    if (url.endsWith('/judge')) {
      const body = JSON.parse(options.body);
      return Response.json({
        verdict: 'a_supported', judge_model: body.judge_model,
        participant: body.acknowledge_participant, explanation: 'The source lists the amount.',
        quote: 'Three-phase charge $1.85/day', page: 4,
      });
    }
    expect(url).toContain('/differences?a=one&b=two');
    return Response.json({ rows: [row], has_pdf: true });
  });
  vi.stubGlobal('fetch', fetch);
  render(<Pairwise comparison={comparison} installed={['one', 'two', 'third', 'independent']} />);
  fireEvent.click(screen.getByRole('button', { name: 'Show differences' }));

  expect(await screen.findByText('Missing from output')).toBeTruthy();
  expect(screen.getByText('Expected entry missing')).toBeTruthy();
  expect(screen.getByRole('link', { name: 'PDF page 4', hidden: true }).getAttribute('href')).toContain('#page=4');
  fireEvent.change(screen.getByLabelText('Judge model (optional)'), { target: { value: 'third' } });
  fireEvent.click(screen.getByRole('button', { name: 'Judge difference' }));
  expect(confirm.mock.calls[0][0]).toMatch(/participated/);
  expect(fetch).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: 'Judge difference' }));
  await screen.findByText('third · Participating judge');
  expect(JSON.parse(fetch.mock.calls[1][1].body).acknowledge_participant).toBe(true);

  fireEvent.change(screen.getByLabelText('Judge model (optional)'), { target: { value: 'independent' } });
  fireEvent.click(screen.getByRole('button', { name: 'Judge difference' }));
  await screen.findByText('independent');
  expect(confirm).toHaveBeenCalledTimes(2);
  expect(JSON.parse(fetch.mock.calls[2][1].body).acknowledge_participant).toBe(false);
});

it('offers saved differences from comparisons without a retained PDF', async () => {
  const fetch = vi.fn(async () => Response.json({
    rows: [{ ...row, kind: 'schedule', a: { page_range: [1, 2], citations: [] }, reference: null }],
    has_pdf: false,
  }));
  vi.stubGlobal('fetch', fetch);
  render(<Pairwise comparison={comparison} installed={[]} />);
  fireEvent.click(screen.getByRole('button', { name: 'Show differences' }));
  expect(await screen.findByText(/was saved without its PDF/)).toBeTruthy();
  expect(screen.getByText('Schedule present')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Judge difference' })).toBeNull();
});
