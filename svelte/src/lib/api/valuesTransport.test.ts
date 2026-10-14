import { afterEach, describe, expect, it, vi } from 'vitest';
import { fetchValueSummary } from './valuesTransport';

describe('fetchValueSummary', () => {
	afterEach(() => vi.unstubAllGlobals());

	it('decodes a bounded summary and forwards its display floor and signal', async () => {
		const controller = new AbortController();
		let requestUrl = '';
		let requestSignal: AbortSignal | null | undefined;
		vi.stubGlobal('fetch', (url: string, init?: RequestInit) => {
			requestUrl = url;
			requestSignal = init?.signal;
			return Promise.resolve({
				ok: true,
				json: () =>
					Promise.resolve({
						result_set_id: 'rs',
						indicator_slug: 'population_per_sqkm',
						grain: 'grid_cell',
						count: 1_000_000,
						finite_count: 900_000,
						percentiles: Array.from({ length: 101 }, (_, index) => index)
					})
			});
		});

		const summary = await fetchValueSummary('p', 'rs', 1, controller.signal);
		expect(requestUrl).toContain('format=summary');
		expect(requestUrl).toContain('minimum=1');
		expect(requestSignal).toBe(controller.signal);
		expect(summary.finiteCount).toBe(900_000);
		expect(summary.values).toHaveLength(101);
		expect(summary.values[0]).toBe(0);
		expect(summary.values[100]).toBe(100);
	});

	it('rejects a summary that is unbounded or not monotonic', async () => {
		vi.stubGlobal('fetch', () =>
			Promise.resolve({
				ok: true,
				json: () =>
					Promise.resolve({
						result_set_id: 'rs',
						count: 3,
						finite_count: 3,
						percentiles: Array.from({ length: 101 }, (_, index) => 100 - index)
					})
			})
		);
		await expect(fetchValueSummary('p', 'rs', null)).rejects.toThrow(/not monotonic/);
	});
});
