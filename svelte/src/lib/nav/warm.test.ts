import { QueryClient } from '@tanstack/svelte-query';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
vi.mock('#lib/api/client.js', () => ({ api: { GET: get } }));

import { atMost, warmPage } from './warm.js';

const asked = () => get.mock.calls.map(([url]) => String(url).split('{project_id}/').at(-1));
beforeEach(() => void get.mockReset());
afterEach(() => void vi.useRealTimers());

test('a page waits for the slowest read only so long, and for a failed one not at all', async () => {
	vi.useFakeTimers();
	const slow = atMost(new Promise(() => {}));
	await vi.advanceTimersByTimeAsync(2000);
	expect(await slow).toBeNull();
	expect(await atMost(Promise.reject(new Error('down')))).toBeNull();
	expect(await atMost(Promise.resolve('read'))).toBe('read');
});

test('a read that fails is asked once and does not stop the others', async () => {
	get.mockRejectedValue(new Error('down'));
	await warmPage(new QueryClient(), 'p', 'data', Promise.resolve(null));
	expect(asked()).toEqual([...new Set(asked())]);
	expect(asked()).toEqual(expect.arrayContaining(['sources', 'city-snapshots']));
});

test('the areas are read ahead only for a project that opens on them', async () => {
	get.mockResolvedValue({
		data: { area_indicators: { items: [{ result_set_id: 'r' }] } },
		response: new Response()
	});
	const draft = (report_by_areas: boolean) =>
		Promise.resolve({ custom_areas: { path: 'a.gpkg', report_by_areas } } as never);
	await warmPage(new QueryClient(), 'p', 'analysis', draft(false));
	expect(asked()).not.toContain('area-summary');
	await warmPage(new QueryClient(), 'p', 'analysis', draft(true));
	expect(asked()).toContain('area-summary');
});
