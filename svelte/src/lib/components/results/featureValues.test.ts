import { describe, expect, it } from 'vitest';
import { applyFeatureValues, clearFeatureValues } from './featureValues';

type SetCall = { source: string; sourceLayer?: string; id: string | number; state: unknown };
type RemoveCall = { source: string; sourceLayer?: string; id?: string | number; key?: string };

function recorder() {
	const sets: SetCall[] = [];
	const removes: RemoveCall[] = [];
	const map = {
		setFeatureState: (target: SetCall, state: unknown) => {
			sets.push({ ...target, state });
		},
		removeFeatureState: (target: RemoveCall, key?: string) => {
			removes.push({ ...target, key });
		}
	} as unknown as Parameters<typeof applyFeatureValues>[0];
	return { map, sets, removes };
}

describe('applyFeatureValues', () => {
	it('sets every finite value in column order', () => {
		const { map, sets, removes } = recorder();
		applyFeatureValues(map, 'result-mvt-grid_cell', 'grid_cell', ['a', 'b'], [1, 2]);
		expect(sets).toEqual([
			{ source: 'result-mvt-grid_cell', sourceLayer: 'grid_cell', id: 'a', state: { v: 1 } },
			{ source: 'result-mvt-grid_cell', sourceLayer: 'grid_cell', id: 'b', state: { v: 2 } }
		]);
		expect(removes).toEqual([]);
	});

	it('skips NaN entries — no state means the opacity expression hides the cell', () => {
		const { map, sets } = recorder();
		applyFeatureValues(map, 'src', 'grid_cell', ['a', 'b', 'c'], Float64Array.from([1, NaN, 3]));
		expect(sets.map((s) => s.id)).toEqual(['a', 'c']);
	});

	it('writes zero, negative and infinite values faithfully (only NaN is "no value")', () => {
		const { map, sets } = recorder();
		applyFeatureValues(map, 'src', undefined, ['a', 'b', 'c'], [0, -5, Infinity]);
		expect(sets.map((s) => [s.id, s.state])).toEqual([
			['a', { v: 0 }],
			['b', { v: -5 }],
			['c', { v: Infinity }]
		]);
	});

	it('threads sourceLayer through (undefined for a GeoJSON source)', () => {
		const { map, sets } = recorder();
		applyFeatureValues(map, 'src', undefined, ['a'], [1]);
		expect(sets[0].sourceLayer).toBeUndefined();
	});
});

describe('clearFeatureValues', () => {
	it('wipes the whole source layer in one call (no per-id removal loop)', () => {
		const { map, removes } = recorder();
		clearFeatureValues(map, 'src', 'grid_cell');
		expect(removes).toEqual([{ source: 'src', sourceLayer: 'grid_cell', key: undefined }]);
	});
});
