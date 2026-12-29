// Which rasters the map draws for a frame, and what the card says on them. The layers
// are taken at their props: MapLibre is not needed to read those.
import { QueryClient } from '@tanstack/svelte-query';
import { flushSync } from 'svelte';
import { expect, test, vi } from 'vitest';
import { render } from 'vitest-browser-svelte';
import type { PaintFrame } from '#lib/analysis/resultsController.svelte.js';
import type { AreaFrame } from '#lib/components/analysis/areaModel.js';
import type { HoverLayer } from '#lib/components/map/featureHover.svelte.js';
import { walkingScale, walkReading } from '#lib/choropleth/index.js';
import { tooltipRows, tooltipTitle, type TooltipDescriptor } from '#lib/components/map/tooltip.js';

type Drawn = {
	url: string;
	scale: { breaks: number[]; colors: string[] };
	opacity: number;
	hoverSlot: string;
	tooltip: TooltipDescriptor;
	onReady?: (url: string) => void;
};
const { hover } = vi.hoisted(() => ({ hover: { layers: undefined as unknown } }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: vi.fn(() => Promise.resolve({ data: { credits: [] } })) },
	apiFetch: vi.fn()
}));
vi.mock('svelte-maplibre-gl', () => {
	const none = () => {};
	return { BackgroundLayer: none, FillLayer: none, GeoJSONSource: none, LineLayer: none };
});
vi.mock('#lib/components/map/StagedMap.svelte', () => ({
	default: (anchor: unknown, props: { children: (anchor: unknown) => void }) =>
		props.children(anchor)
}));
// Tested on its own, on a real map.
vi.mock('#lib/components/map/StudyAreaGround.svelte', () => ({ default: () => {} }));
vi.mock('#lib/components/map/ValueRasterLayer.svelte', async () => ({
	default: (await import('#lib/test/ValueRasterStub.svelte')).default
}));
vi.mock('#lib/components/map/MapHover.svelte', () => ({
	default: (_: unknown, props: { layers: unknown }) => (hover.layers = () => props.layers)
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import ResultsMapImplementation from './ResultsMapImplementation.svelte';

const walk: PaintFrame = {
	rasterUrl: '/walk.json',
	noneUrl: '/none.json',
	scale: walkingScale(2000),
	transparentBelow: null,
	format: walkReading(2000)
};
const share: PaintFrame = {
	rasterUrl: '/share.json',
	scale: { breaks: [50], colors: ['#111111', '#222222'], min: 0, max: 100 },
	transparentBelow: null
};

const mount = async (given: Record<string, unknown>) => {
	const props = $state<Record<string, unknown>>({
		projectId: 'p1',
		metricLabel: 'Access to a bar',
		metricUnit: '% with access',
		...given
	});
	await render(Harness, {
		props: { client: new QueryClient(), editor: ResultsMapImplementation as never, props }
	});
	return props;
};
const drawn = () =>
	[...document.querySelectorAll('[data-testid="value-raster"]')].map(
		(element) => (element as unknown as { layer: Drawn }).layer
	);
const layer = (url: string) => drawn().find((one) => one.url === url);
const urls = () =>
	drawn()
		.map((one) => one.url)
		.sort();
const card = (tooltip: TooltipDescriptor, props: Record<string, unknown>) => [
	tooltipTitle(tooltip, props),
	...tooltipRows(tooltip, props).map((row) => row.value)
];

test('squares without a result are drawn beside the walks, in the last colour', async () => {
	await mount({ frame: walk });
	expect(urls()).toEqual(['/none.json', '/walk.json']);
	const none = layer('/none.json')!;
	expect([none.scale.breaks, none.scale.colors]).toEqual([[], [walk.scale.colors.at(-1)]]);
	expect(none.opacity).toBe(layer('/walk.json')!.opacity);
	// A card pinned on one is looked up in its own raster, not in the walks' above it.
	expect(none.hoverSlot).not.toBe(layer('/walk.json')!.hoverSlot);
});

test('they are drawn alone where no street point reached one', async () => {
	await mount({ frame: { ...walk, rasterUrl: null } });
	expect(urls()).toEqual(['/none.json']);
});

test('the card says a walk in metres or kilometres, and more than the search past it', async () => {
	await mount({ frame: walk });
	const { tooltip } = layer('/walk.json')!;
	expect(card(tooltip, { v: 350.4 })).toEqual(['Access to a bar', '350 m']);
	expect(card(tooltip, { v: 1414 })).toEqual(['Access to a bar', '1.4 km']);
	// The raster's own value there is a mark, not a distance.
	expect(card(layer('/none.json')!.tooltip, { v: 1 })).toEqual([
		'Access to a bar',
		'More than 2 km'
	]);
});

test('the card of a share keeps the indicator’s unit', async () => {
	await mount({ frame: share });
	expect(card(layer('/share.json')!.tooltip, { v: 40 })).toEqual([
		'Access to a bar',
		'40.0% with access'
	]);
});

test('the next frame loads unseen, both rasters of it, and one it shares is drawn once', async () => {
	const ready = vi.fn();
	const props = await mount({ frame: share, staged: walk, onTilesReady: ready });
	expect(urls()).toEqual(['/none.json', '/share.json', '/walk.json']);
	for (const url of ['/none.json', '/walk.json']) {
		expect(layer(url)!.opacity).toBe(0);
		layer(url)!.onReady!(url);
	}
	expect(ready.mock.calls.flat()).toEqual(['/none.json', '/walk.json']);
	expect(layer('/share.json')!.onReady).toBeUndefined();

	Object.assign(props, { frame: walk, staged: { ...walk, rasterUrl: '/walk-2.json' } });
	await expect.poll(urls).toEqual(['/none.json', '/walk-2.json', '/walk.json']);
	expect(layer('/none.json')!.opacity).toBeGreaterThan(0);

	// The card pinned on a shown square keeps its layer when another frame is staged.
	const { tooltip } = layer('/walk.json')!;
	props.staged = null;
	await expect.poll(urls).toEqual(['/none.json', '/walk.json']);
	expect(layer('/walk.json')!.tooltip).toBe(tooltip);
});

test('an area says the same: a walk, or more than the search', async () => {
	const areas = {
		summary: { file_overlaps: false },
		measure: { slug: 'walk', label: 'Access to a bar', unitLabel: 'm' },
		scale: walk.scale,
		format: walk.format
	} as unknown as AreaFrame;
	const props = await mount({ frame: null, areas });
	const says = (walk: number) => {
		const [area] = [...(hover.layers as () => Map<string, HoverLayer>)().values()];
		return card(area.tooltip!, { name: 'North', v: walk });
	};
	expect(says(1400)).toEqual(['North', '1.4 km']);
	expect(says(2001)).toEqual(['North', 'More than 2 km']);
	props.areas = { ...areas, format: undefined };
	flushSync();
	expect(says(40)).toEqual(['North', '40 m']);
});
