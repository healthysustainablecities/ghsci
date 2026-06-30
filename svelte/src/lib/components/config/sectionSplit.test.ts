import { describe, it, expect } from 'vitest';
import { splitAdvanced } from './sectionSplit';

describe('splitAdvanced', () => {
	const full = {
		properties: {
			population: { $ref: '#/$defs/PopulationConfig' },
			poi: { $ref: '#/$defs/PoiConfig' }
		},
		$defs: {
			PopulationConfig: {
				type: 'object',
				required: ['grid_method'],
				properties: {
					grid_method: { type: 'string' },
					grid_crs: { type: 'string', 'x-ui': { advanced: true } },
					threshold: { $ref: '#/$defs/Threshold', 'x-ui': { advanced: true } }
				}
			},
			PoiConfig: { type: 'object', properties: { a: { type: 'string' } } },
			Threshold: { type: 'object' }
		}
	};

	it('splits a section into disjoint basic/advanced key sets by x-ui.advanced', () => {
		const split = splitAdvanced(full, 'population');
		expect(split).not.toBeNull();
		expect(split!.basic.keys).toEqual(['grid_method']);
		expect([...split!.advanced.keys].sort()).toEqual(['grid_crs', 'threshold']);
		// the two subsets are disjoint
		expect(split!.basic.keys.some((k) => split!.advanced.keys.includes(k))).toBe(false);
	});

	it('returns null when a section has no advanced fields', () => {
		expect(splitAdvanced(full, 'poi')).toBeNull();
	});
});
