import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';

vi.mock('svelte-maplibre-gl', async () => {
	const stub = (await import('#lib/test/MapLayerStub.svelte')).default;
	return {
		GeoJSONSource: stub,
		FillLayer: stub,
		LineLayer: stub,
		SymbolLayer: stub
	};
});

import AreaOutlines, { AREA_LABEL_LIMIT } from './AreaOutlines.svelte';

const collection = (n: number) => ({
	type: 'FeatureCollection' as const,
	features: Array.from({ length: n }, (_, i) => ({
		type: 'Feature' as const,
		properties: { name: `Area ${i + 1}`, overlaps: false },
		geometry: { type: 'Polygon' as const, coordinates: [] as number[][][] }
	}))
});
const empty = { type: 'FeatureCollection' as const, features: [] };

test('the name labels show for a few areas', async () => {
	const screen = await render(AreaOutlines, { areas: collection(3), outside: empty });
	await expect.element(screen.getByTestId('map-layer').nth(0)).toBeInTheDocument();
	expect(document.querySelector('[data-layer="preview-areas:label"]')).not.toBeNull();
});

test('the name labels are dropped above the limit, the outlines stay', async () => {
	expect(AREA_LABEL_LIMIT).toBe(200);
	await render(AreaOutlines, { areas: collection(AREA_LABEL_LIMIT + 1), outside: empty });
	expect(document.querySelector('[data-layer="preview-areas:label"]')).toBeNull();
	expect(document.querySelector('[data-layer="preview-areas:outline"]')).not.toBeNull();
});

test('exactly the limit still shows the labels', async () => {
	await render(AreaOutlines, { areas: collection(AREA_LABEL_LIMIT), outside: empty });
	expect(document.querySelector('[data-layer="preview-areas:label"]')).not.toBeNull();
});
