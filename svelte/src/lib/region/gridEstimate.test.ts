import { describe, expect, test } from 'vitest';
import { gridEstimateInput } from './gridEstimate';

const region = { kind: 'bounds' as const, bbox: [0, 0, 1, 1] as [number, number, number, number] };
const lattice = { name: 'g1_mollweide_100m', cell_size_m: 100, crs: 'ESRI:54009' };

describe('gridEstimateInput', () => {
	test('a region that cannot be previewed yields no estimate', () => {
		// Nothing to measure: the backend would reject it, and asking anyway spends
		// a request to be told so.
		expect(
			gridEstimateInput({ kind: 'place' }, { method: 'metric_regular', grid_size_m: 100 }, null)
		).toBeNull();
	});

	test('metric_regular uses the grain it is handed', () => {
		expect(gridEstimateInput(region, { method: 'metric_regular', grid_size_m: 250 }, null)).toEqual(
			{
				region,
				gridSizeM: 250
			}
		);
	});

	test('metric_regular with no usable grain yields no estimate', () => {
		// A half-typed or cleared grain field: no claim rather than a wrong one.
		expect(
			gridEstimateInput(region, { method: 'metric_regular', grid_size_m: null }, null)
		).toBeNull();
		expect(
			gridEstimateInput(region, { method: 'metric_regular', grid_size_m: 0 }, null)
		).toBeNull();
	});

	test('canonical takes the grain from the selected lattice, not the draft', () => {
		// The draft's grid_size_m is meaningless in this mode; the lattice decides.
		expect(gridEstimateInput(region, { method: 'canonical', grid_size_m: 999 }, lattice)).toEqual({
			region,
			gridSizeM: 100
		});
	});

	test('canonical before the grid catalog resolves yields no estimate', () => {
		expect(gridEstimateInput(region, { method: 'canonical' }, null)).toBeNull();
	});

	test('raster_pixels makes no claim at all', () => {
		// The streaming legacy-parity path has its own memory profile; the cell
		// estimator does not describe it, so nothing may warn from it.
		expect(gridEstimateInput(region, { method: 'raster_pixels' }, lattice)).toBeNull();
	});
});
