import { describe, expect, it } from 'vitest';
import { syncFeatureValues, type ValueMap } from './featureValues';

type SetCall = { source: string; sourceLayer?: string; id: string | number; state: unknown };
type RemoveCall = { source: string; sourceLayer?: string; id: string | number; key?: string };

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
	} as unknown as Parameters<typeof syncFeatureValues>[0];
	return { map, sets, removes };
}

const sync = (prev: ValueMap, next: ValueMap, sourceLayer?: string) => {
	const r = recorder();
	syncFeatureValues(r.map, 'result-mvt-grid_cell', sourceLayer, prev, next);
	return r;
};

describe('syncFeatureValues', () => {
	it('sets every id on a first paint', () => {
		const { sets, removes } = sync({}, { a: 1, b: 2 });
		expect(sets.map((s) => [s.id, s.state])).toEqual([
			['a', { v: 1 }],
			['b', { v: 2 }]
		]);
		expect(removes).toEqual([]);
	});

	it('writes nothing when the values are unchanged', () => {
		// Re-running the effect (a hover, a resize) must not repaint 33k features.
		const { sets, removes } = sync({ a: 1, b: 2 }, { a: 1, b: 2 });
		expect(sets).toEqual([]);
		expect(removes).toEqual([]);
	});

	it('touches only the ids whose value actually changed', () => {
		const { sets } = sync({ a: 1, b: 2 }, { a: 1, b: 99 });
		expect(sets).toHaveLength(1);
		expect(sets[0]).toMatchObject({ id: 'b', state: { v: 99 } });
	});

	it('clears ids the new metric does not cover', () => {
		// The regression this exists for: without the removal pass, `b` keeps the
		// previous metric's value and paints its colour inside the new map.
		const { sets, removes } = sync({ a: 1, b: 2 }, { a: 5 });
		expect(sets).toEqual([
			{ source: 'result-mvt-grid_cell', sourceLayer: undefined, id: 'a', state: { v: 5 } }
		]);
		expect(removes).toEqual([
			{ source: 'result-mvt-grid_cell', sourceLayer: undefined, id: 'b', key: 'v' }
		]);
	});

	it("removes only the value key, so the source's hover state survives", () => {
		const { removes } = sync({ a: 1 }, {});
		expect(removes[0].key).toBe('v');
	});

	it('threads sourceLayer through both passes for a vector source', () => {
		const { sets, removes } = sync({ gone: 1 }, { kept: 2 }, 'grid_cell');
		expect(sets[0].sourceLayer).toBe('grid_cell');
		expect(removes[0].sourceLayer).toBe('grid_cell');
	});
});
