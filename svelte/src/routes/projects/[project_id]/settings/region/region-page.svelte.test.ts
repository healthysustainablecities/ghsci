import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// Controllable preview POST (hoisted so the mock factory can see it).
const { post } = vi.hoisted(() => ({ post: vi.fn() }));
vi.mock('$lib/api/client', () => ({
	api: {
		POST: post,
		// autosave PUT + hydrate GET must never hit the real network.
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		GET: vi.fn().mockResolvedValue({ data: undefined, error: undefined, response: { status: 200 } })
	}
}));
// Stub the map so the page renders without MapLibre/WebGL.
vi.mock('$lib/components/widgets/MapPreview.svelte', async () => ({
	default: (await import('$lib/test/MapPreviewStub.svelte')).default
}));

import Harness from './RegionPageTestHarness.svelte';
import { projectStore } from '$lib/stores/project.svelte';

function deferred<T>() {
	let resolve!: (value: T) => void;
	const promise = new Promise<T>((r) => (resolve = r));
	return { promise, resolve };
}

function ok(bbox: number[]) {
	return {
		data: { kind: 'bounds', area_sqkm: 1, bbox, centroid: [0, 0] },
		error: undefined
	};
}

async function fillBounds(
	screen: ReturnType<typeof render>,
	[minLon, minLat, maxLon, maxLat]: number[]
) {
	await screen.getByRole('spinbutton', { name: 'Min lon' }).fill(String(minLon));
	await screen.getByRole('spinbutton', { name: 'Min lat' }).fill(String(minLat));
	await screen.getByRole('spinbutton', { name: 'Max lon' }).fill(String(maxLon));
	await screen.getByRole('spinbutton', { name: 'Max lat' }).fill(String(maxLat));
}

beforeEach(() => {
	localStorage.clear();
	post.mockReset();
	projectStore.id = 'p-test';
	projectStore.config.country = null;
	projectStore.config.region = { kind: 'bounds' };
});

test('place country selector reuses project country by default', async () => {
	post.mockResolvedValue(ok([0, 0, 1, 1]));
	projectStore.config.country = { code: 'ES' };
	projectStore.config.region = { kind: 'place', query: 'Las Palmas' };

	const screen = render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText(/^ES$/)).toBeInTheDocument();
	await expect.element(screen.getByRole('textbox', { name: 'Place' })).toHaveValue('Las Palmas');
});

test('saved place country overrides project country in region settings', async () => {
	post.mockResolvedValue(ok([0, 0, 1, 1]));
	projectStore.config.country = { code: 'ES' };
	projectStore.config.region = { kind: 'place', query: 'Turin', country_code: 'IT' };

	const screen = render(Harness, { client: new QueryClient() });

	await expect.element(screen.getByText(/^IT$/)).toBeInTheDocument();
	await expect.element(screen.getByRole('textbox', { name: 'Place' })).toHaveValue('Turin');
});

test('a commit resolving after an external config change is dropped', async () => {
	// The double-Update race is UI-guarded (the button is disabled while
	// validating), so the reachable stale-commit path is an EXTERNAL config
	// reassignment — hydrate()/open() replacing the whole config object — landing
	// while a preview is still in flight. The id/configRef guard must drop the
	// stale write.
	const a = deferred<ReturnType<typeof ok>>();
	post.mockReturnValueOnce(a.promise);

	const screen = render(Harness, { client: new QueryClient() });

	// Update region A → its preview POST is left pending.
	await fillBounds(screen, [-1, -1, 1, 1]);
	await screen.getByRole('button', { name: /update/i }).click();
	expect(post).toHaveBeenCalledTimes(1);

	// External reassignment (mimics ProjectStore.hydrate()/open() swapping the
	// whole config to a different region) while A's preview is pending.
	projectStore.config = {
		...projectStore.config,
		region: { kind: 'bounds', bbox: [9, 9, 10, 10] }
	};

	// A's preview now resolves — it must NOT overwrite the externally-set region.
	a.resolve(ok([-1, -1, 1, 1]));
	await new Promise((r) => setTimeout(r, 50));
	expect(projectStore.config.region.bbox).toEqual([9, 9, 10, 10]);
});

test('repeat Update of the same region re-validates against the backend (staleTime:0)', async () => {
	post.mockResolvedValue(ok([-1, -1, 1, 1]));

	const screen = render(Harness, { client: new QueryClient() });
	await fillBounds(screen, [-1, -1, 1, 1]);

	await screen.getByRole('button', { name: /update/i }).click();
	await expect.poll(() => post.mock.calls.length).toBe(1);

	// Same region again → with staleTime:0 the commit gate must still POST (a
	// cached display result is not a substitute for re-validation).
	await screen.getByRole('button', { name: /update/i }).click();
	await expect.poll(() => post.mock.calls.length).toBe(2);
});
