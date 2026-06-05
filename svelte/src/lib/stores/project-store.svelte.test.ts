import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// Control the draft PUT so we can simulate transient vs permanent failures.
const { put } = vi.hoisted(() => ({ put: vi.fn() }));
vi.mock('$lib/api/client', () => ({
	api: { PUT: put, GET: vi.fn(), POST: vi.fn() }
}));

import { projectStore } from './project.svelte';

describe('ProjectStore autosave resilience', () => {
	beforeEach(() => {
		localStorage.clear();
		put.mockReset();
		vi.useFakeTimers();
	});
	afterEach(() => {
		vi.useRealTimers();
	});

	it('retries a transient save failure (network / 5xx) until it succeeds', async () => {
		put
			.mockResolvedValueOnce({ error: { detail: 'boom' }, response: { status: 503 } })
			.mockResolvedValueOnce({ error: undefined, response: { status: 200 } });

		await projectStore.create('Retry Test'); // create → immediate save → first PUT fails
		expect(put).toHaveBeenCalledTimes(1);
		expect(projectStore.syncStatus).toBe('error');

		await vi.advanceTimersByTimeAsync(2000); // backoff elapses → retry succeeds
		expect(put).toHaveBeenCalledTimes(2);
		expect(projectStore.syncStatus).toBe('synced');
	});

	it('does NOT retry a 4xx — the draft is rejected; the next edit re-attempts', async () => {
		put.mockResolvedValue({ error: { detail: 'bad' }, response: { status: 422 } });

		await projectStore.create('Bad Draft');
		expect(put).toHaveBeenCalledTimes(1);
		expect(projectStore.syncStatus).toBe('error');

		await vi.advanceTimersByTimeAsync(60_000); // well past any backoff window
		expect(put).toHaveBeenCalledTimes(1); // never retried
	});

	it('createExample seeds a complete, apply-ready Las Palmas config and persists it', async () => {
		put.mockResolvedValue({ error: undefined, response: { status: 200 } });

		await projectStore.createExample();
		expect(put).toHaveBeenCalledTimes(1);
		expect(projectStore.syncStatus).toBe('synced');
		expect(projectStore.config.codename).toBe('las-palmas-example');
		// The whole point of the example: a real region, so it validates out of the box.
		expect(projectStore.config.region.bbox).toBeDefined();
	});
});
