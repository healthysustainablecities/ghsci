import type * as GeoJSON from 'geojson';
import { describe, expect, it } from 'vitest';
import { featureCollectionBounds } from './bounds';

function fc(features: GeoJSON.Feature[]): GeoJSON.FeatureCollection {
	return { type: 'FeatureCollection', features };
}
function point(lng: number, lat: number): GeoJSON.Feature {
	return { type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: [lng, lat] } };
}
function polygon(ring: [number, number][]): GeoJSON.Feature {
	return {
		type: 'Feature',
		properties: {},
		geometry: { type: 'Polygon', coordinates: [ring] }
	};
}

describe('featureCollectionBounds', () => {
	it('returns null for empty / nullish collections', () => {
		expect(featureCollectionBounds(undefined)).toBeNull();
		expect(featureCollectionBounds(null)).toBeNull();
		expect(featureCollectionBounds(fc([]))).toBeNull();
	});

	it('spans a mixed Point + Polygon collection (the data-grain mix)', () => {
		const collection = fc([
			point(1, 2),
			polygon([
				[0, 0],
				[3, 4],
				[2, 1],
				[0, 0]
			])
		]);
		expect(featureCollectionBounds(collection)).toEqual([0, 0, 3, 4]);
	});

	it('handles a dense Point collection (sample_point grain)', () => {
		const pts = Array.from({ length: 500 }, (_, i) => point(-1 + i * 0.01, 40 + i * 0.002));
		expect(featureCollectionBounds(fc(pts))).toEqual([-1, 40, -1 + 499 * 0.01, 40 + 499 * 0.002]);
	});

	it('skips non-finite coordinates without poisoning the bounds', () => {
		const collection = fc([point(Number.NaN, Number.NaN), point(5, 6), point(7, 8)]);
		expect(featureCollectionBounds(collection)).toEqual([5, 6, 7, 8]);
	});
});
