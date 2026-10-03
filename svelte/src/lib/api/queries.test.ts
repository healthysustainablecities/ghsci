import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// `vi.mock` is hoisted, so the mock fn must come from `vi.hoisted`.
const { post } = vi.hoisted(() => ({ post: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({ api: { POST: post } }));

import { fetchRegionPreview, type RegionInput } from './queries';

beforeEach(() => {
	post.mockReset();
	post.mockResolvedValue({
		data: { kind: 'bounds', area_sqkm: 1, bbox: [0, 0, 1, 1], centroid: [0.5, 0.5] },
		error: undefined
	});
});

describe('region preview query cache', () => {
	it('dedupes identical query keys into a single request', async () => {
		const client = new QueryClient();
		const region: RegionInput = { kind: 'bounds', bbox: [0, 0, 1, 1] };
		const opts = {
			queryKey: ['region-preview', region],
			queryFn: () => fetchRegionPreview(region)
		};
		// Two concurrent fetches with the SAME key → one underlying POST.
		await Promise.all([client.fetchQuery(opts), client.fetchQuery(opts)]);
		expect(post).toHaveBeenCalledTimes(1);

		// A different region is a different key → a new request.
		const other: RegionInput = { kind: 'bounds', bbox: [2, 2, 3, 3] };
		await client.fetchQuery({
			queryKey: ['region-preview', other],
			queryFn: () => fetchRegionPreview(other)
		});
		expect(post).toHaveBeenCalledTimes(2);
	});
});
