import { describe, expect, it, vi } from 'vitest';
import type { Map as MlMap } from 'maplibre-gl';
import { applyMapView, MAP_VIEWS, raiseBuildings, syncBuildings } from './mapView';

function fakeMap(layers: string[] = []) {
	const have = new Set(layers);
	const map = {
		easeTo: vi.fn(),
		isStyleLoaded: () => true,
		getLayer: (id: string) => (have.has(id) ? { id } : undefined),
		addLayer: vi.fn((l: { id: string }) => have.add(l.id)),
		removeLayer: vi.fn((id: string) => have.delete(id)),
		getStyle: () => ({ sources: { raster: { type: 'raster' }, openmaptiles: { type: 'vector' } } })
	};
	return { map: map as unknown as MlMap, ...map };
}

describe('MAP_VIEWS', () => {
	it('lists the three views with their labels', () => {
		expect(MAP_VIEWS.map((v) => [v.value, v.label])).toEqual([
			['flat', '2D'],
			['tilted', 'Tilted'],
			['buildings', '3D buildings']
		]);
	});
});

describe('applyMapView', () => {
	it.each([
		['flat', 0, 0],
		['tilted', 50, -17],
		['buildings', 60, -17]
	] as const)('%s eases to pitch %i, bearing %i', (view, pitch, bearing) => {
		const { map, easeTo } = fakeMap();
		applyMapView(map, view);
		expect(easeTo).toHaveBeenCalledWith(expect.objectContaining({ pitch, bearing }));
	});
});

describe('syncBuildings', () => {
	it('adds the extrusion layer once, from the first vector source', () => {
		const { map, addLayer } = fakeMap();
		syncBuildings(map, true);
		syncBuildings(map, true);
		expect(addLayer).toHaveBeenCalledTimes(1);
		expect(addLayer).toHaveBeenCalledWith(
			expect.objectContaining({
				id: 'map-view-buildings',
				type: 'fill-extrusion',
				source: 'openmaptiles',
				'source-layer': 'building',
				minzoom: 12
			})
		);
	});

	it('removes it when off, and does nothing when it is absent', () => {
		const { map, removeLayer } = fakeMap(['map-view-buildings']);
		syncBuildings(map, false);
		expect(removeLayer).toHaveBeenCalledWith('map-view-buildings');
		syncBuildings(map, false);
		expect(removeLayer).toHaveBeenCalledTimes(1);
	});
});

describe('raiseBuildings', () => {
	const ordered = (order: string[]) => {
		const moveLayer = vi.fn();
		const map = {
			getLayer: (id: string) => (order.includes(id) ? { id } : undefined),
			getLayersOrder: () => order,
			moveLayer
		} as unknown as MlMap;
		return { map, moveLayer };
	};

	it('puts the buildings over a layer added after them', () => {
		const { map, moveLayer } = ordered(['map-view-buildings', 'result-surface']);
		raiseBuildings(map);
		expect(moveLayer).toHaveBeenCalledWith('map-view-buildings');
	});

	it('moves nothing when they are on top, or not up', () => {
		for (const order of [['result-surface', 'map-view-buildings'], ['result-surface']]) {
			const { map, moveLayer } = ordered(order);
			raiseBuildings(map);
			expect(moveLayer).not.toHaveBeenCalled();
		}
	});
});
