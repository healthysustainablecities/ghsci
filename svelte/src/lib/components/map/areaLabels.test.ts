import { describe, expect, test } from 'vitest';
import type * as GeoJSON from 'geojson';
import { areaLabelFeatures } from './areaLabels';

const square = (x: number, y: number, side: number): GeoJSON.Position[][] => [
	[
		[x, y],
		[x + side, y],
		[x + side, y + side],
		[x, y + side],
		[x, y]
	]
];

const collection = (...features: GeoJSON.Feature[]): GeoJSON.FeatureCollection => ({
	type: 'FeatureCollection',
	features
});

describe('areaLabelFeatures', () => {
	test('an area split in pieces is labelled once, on its largest piece', () => {
		const labels = areaLabelFeatures(
			collection({
				type: 'Feature',
				properties: { name: 'Distrito 8', overlaps: false },
				geometry: { type: 'MultiPolygon', coordinates: [square(0, 0, 1), square(5, 5, 3)] }
			})
		);
		expect(labels.features).toHaveLength(1);
		expect(labels.features[0].geometry).toEqual({
			type: 'Polygon',
			coordinates: square(5, 5, 3)
		});
		expect(labels.features[0].properties).toEqual({ name: 'Distrito 8', size: 9 });
	});

	test('a hole counts against its piece', () => {
		const holed = [...square(0, 0, 4), ...square(0.5, 0.5, 3)];
		const labels = areaLabelFeatures(
			collection({
				type: 'Feature',
				properties: { name: 'Ring' },
				geometry: { type: 'MultiPolygon', coordinates: [holed, square(10, 10, 3)] }
			})
		);
		expect(labels.features[0].geometry).toEqual({
			type: 'Polygon',
			coordinates: square(10, 10, 3)
		});
	});

	test('a polygon keeps its shape; its size orders the labels', () => {
		const labels = areaLabelFeatures(
			collection(
				{
					type: 'Feature',
					properties: { name: 'Distrito 1' },
					geometry: { type: 'Polygon', coordinates: square(0, 0, 10) }
				},
				{
					type: 'Feature',
					properties: { name: 'Barrio A' },
					geometry: { type: 'Polygon', coordinates: square(1, 1, 2) }
				}
			)
		);
		expect(labels.features.map((f) => f.properties)).toEqual([
			{ name: 'Distrito 1', size: 100 },
			{ name: 'Barrio A', size: 4 }
		]);
	});
});
