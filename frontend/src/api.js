import { useEffect } from 'react';

export async function api(path, options) {
  const response = await fetch('/api/v1' + path, options);
  const data = await response.json().catch(() => null);
  if (response.status === 413) throw new Error('PDFs must be 30 MB or smaller.');
  if (!response.ok) {
    const detail = Array.isArray(data?.detail) ? data.detail.map(issue => issue.msg).join(' ') : data?.detail;
    throw new Error(detail || 'RateScan could not reach the API.');
  }
  return data;
}

export function usePoll(load, key, interval, onData, onError) {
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
