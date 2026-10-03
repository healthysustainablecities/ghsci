import { render } from 'vitest-browser-svelte';
import { describe, expect, it, vi } from 'vitest';
import { pickTopmost, type QueriedFeature } from './featureHover.svelte';
import FeatureHoverHarness from './FeatureHoverHarness.svelte';

const sourceToSlug = (s: string) => (s.startsWith('mvt-') ? s.slice(4) : s);

describe('pickTopmost', () => {
	it('picks the first non-cluster feature and resolves its slug', () => {
		const feats: QueriedFeature[] = [
			{ source: 'poi', id: 'a', properties: { name: 'X' } },
			{ source: 'grid_cell', id: 'b', properties: {} }
		];
		expect(pickTopmost(feats, sourceToSlug)).toEqual({
			slug: 'poi',
			source: 'poi',
			sourceLayer: undefined,
			id: 'a',
			properties: { name: 'X' }
		});
	});

	it('skips cluster aggregates', () => {
		const feats: QueriedFeature[] = [
			{ source: 'poi', id: 1, properties: { cluster: true, point_count: 9 } },
			{ source: 'poi', id: 'real', properties: { name: 'Y' } }
		];
		expect(pickTopmost(feats, sourceToSlug)?.id).toBe('real');
	});

	it('maps an mvt- source back to its slug', () => {
		expect(pickTopmost([{ source: 'mvt-network', id: 'e1' }], sourceToSlug)?.slug).toBe('network');
	});

	it('returns null when nothing matches', () => {
		expect(pickTopmost([], sourceToSlug)).toBeNull();
		expect(
			pickTopmost([{ source: 'poi', properties: { cluster: true } }], sourceToSlug)
		).toBeNull();
	});
});

describe('createFeatureHover', () => {
	function fakeMap(features: QueriedFeature[]) {
		const handlers: Record<string, (e: unknown) => void> = {};
		const canvas = { style: { cursor: '' } };
		const map = {
			on: (ev: string, cb: (e: unknown) => void) => {
				handlers[ev] = cb;
			},
			off: () => {},
			getLayer: (id: string) => ({ id }),
			queryRenderedFeatures: () => features,
			getCanvas: () => canvas,
			getZoom: () => zoom.value
		} as unknown as import('maplibre-gl').Map;
		return { map, canvas, zoom, fire: (ev: string, e: unknown) => handlers[ev]?.(e) };
	}
	const zoom = { value: 14 };

	it('sets the hovered feature + pointer on a hit, clears on mouseout', async () => {
		// Run the rAF callback synchronously so the hit-test resolves in-test.
		vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
			cb(0);
			return 1;
		});
		vi.stubGlobal('cancelAnimationFrame', () => {});

		const { map, canvas, fire } = fakeMap([{ source: 'poi', id: 'a', properties: { name: 'X' } }]);
		const screen = await render(FeatureHoverHarness, {
			map,
			layerIds: ['poi:circle'],
			sourceToSlug
		});

		fire('mousemove', { point: { x: 1, y: 1 }, lngLat: { lng: 5, lat: 6 } });
		await expect.element(screen.getByTestId('slug')).toHaveTextContent('poi');
		expect(canvas.style.cursor).toBe('pointer');

		fire('mouseout', {});
		await expect.element(screen.getByTestId('slug')).toHaveTextContent('none');
		expect(canvas.style.cursor).toBe('');

		vi.unstubAllGlobals();
	});

	it('drops hits on a pyramid layer below its native zoom (aggregate blocks)', async () => {
		// Returns 0 (not 1) so the controller's per-frame coalescing flag resets
		// and a SECOND mousemove is hit-tested too.
		vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
			cb(0);
			return 0;
		});
		vi.stubGlobal('cancelAnimationFrame', () => {});

		const { map, canvas, zoom, fire } = fakeMap([
			{ source: 'mvt-grid_cell', id: 'cell-1', properties: {} }
		]);
		const screen = await render(FeatureHoverHarness, {
			map,
			layerIds: ['grid_cell:fill'],
			sourceToSlug,
			nativeMinZoom: (slug: string) => (slug === 'grid_cell' ? 12 : null)
		});

		zoom.value = 8; // overview blocks: one member's id stands for the block
		fire('mousemove', { point: { x: 1, y: 1 }, lngLat: { lng: 5, lat: 6 } });
		await expect.element(screen.getByTestId('slug')).toHaveTextContent('none');
		expect(canvas.style.cursor).toBe('');

		zoom.value = 12; // native cells: interaction resumes
		fire('mousemove', { point: { x: 1, y: 1 }, lngLat: { lng: 5, lat: 6 } });
		await expect.element(screen.getByTestId('slug')).toHaveTextContent('grid_cell');
		expect(canvas.style.cursor).toBe('pointer');

		vi.unstubAllGlobals();
	});
});
