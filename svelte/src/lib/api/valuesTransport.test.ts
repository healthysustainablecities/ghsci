import { afterEach, describe, expect, it, vi } from 'vitest';
import { fetchValueClasses, fetchValueSummary } from './valuesTransport';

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

describe('fetchValueClasses', () => {
	afterEach(() => vi.unstubAllGlobals());

	const answer = (body: Record<string, unknown>) =>
		vi.stubGlobal('fetch', () => Promise.resolve({ ok: true, json: () => Promise.resolve(body) }));

	it('asks for the counts at the breaks of a scale, with the display floor and signal', async () => {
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
						breaks: [14.285714285714286, 40],
						cells: [1, 2, 3],
						population: [10, 20, 70]
					})
			});
		});

		const counts = await fetchValueClasses(
			'p',
			'rs',
			[14.285714285714286, 40],
			1,
			controller.signal
		);
		const query = new URL(requestUrl, 'http://x').searchParams;
		expect(query.get('format')).toBe('classes');
		expect(query.getAll('breaks')).toEqual(['14.285714285714286', '40']);
		expect(query.get('minimum')).toBe('1');
		expect(requestSignal).toBe(controller.signal);
		expect(counts).toEqual({
			resultSetId: 'rs',
			breaks: [14.285714285714286, 40],
			cells: [1, 2, 3],
			population: [10, 20, 70]
		});
	});

	it('reads no population as none', async () => {
		answer({ result_set_id: 'rs', breaks: [], cells: [4], population: null });
		expect((await fetchValueClasses('p', 'rs', [], null)).population).toBeNull();
	});

	it('refuses counts for other breaks or of the wrong shape', async () => {
		answer({ result_set_id: 'rs', breaks: [10], cells: [1, 2], population: null });
		await expect(fetchValueClasses('p', 'rs', [20], null)).rejects.toThrow(/breaks/);
		answer({ result_set_id: 'rs', breaks: [10], cells: [1, 2, 3], population: null });
		await expect(fetchValueClasses('p', 'rs', [10], null)).rejects.toThrow(/counts/);
		answer({ result_set_id: 'rs', breaks: [10], cells: [1, -2], population: [1, 1] });
		await expect(fetchValueClasses('p', 'rs', [10], null)).rejects.toThrow(/counts/);
		answer({ result_set_id: 'other', breaks: [10], cells: [1, 2], population: null });
		await expect(fetchValueClasses('p', 'rs', [10], null)).rejects.toThrow(/identity/);
	});
});
