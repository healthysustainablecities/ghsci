import { expect, it, vi } from 'vitest';

import { rasterHit } from './rasterHover';
import type { RasterTileJson } from './valueRaster';

vi.mock('proj4', () => {
	throw new Error('chunk gone');
});

it('a projection that cannot be loaded is unavailable until retryAt, not asked for again at once', async () => {
	const tj = {} as RasterTileJson;
	let first: ReturnType<typeof rasterHit>;
	await new Promise<void>((woken) => {
		first = rasterHit(tj, [0, 0], woken);
	});
	expect(first).toBeUndefined();

	const again = vi.fn();
	const second = rasterHit(tj, [0, 0], again);
	expect(second).toEqual({ retryAt: expect.any(Number) });
	expect((second as { retryAt: number }).retryAt).toBeGreaterThan(Date.now());
	await new Promise((tick) => setTimeout(tick, 50));
	expect(again).not.toHaveBeenCalled();
});
