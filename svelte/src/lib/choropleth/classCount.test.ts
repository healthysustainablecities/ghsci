// `classes` in `src/ghsci/colours.json` set to 7: which maps follow it. In a file of its
// own, as the count is read when the modules load.
import { expect, it, vi } from 'vitest';
import { areaScale } from '#lib/components/analysis/areaModel.js';
import { classify } from './classification';
import { DEFAULT_CLASSIFICATION, fixedScaleFor, PERCENT_BREAKS } from './index';

vi.mock('#lib/colours/index.js', async (original) => ({
	...(await original<typeof import('#lib/colours/index.js')>()),
	CLASSES: 7
}));

const VALUES = Array.from({ length: 100 }, (_, i) => i + 1);
const breaksOf = (unit: string | null, range?: readonly [number, number]) => {
	const { classification, domain } = fixedScaleFor(unit, range)!;
	return classify([], classification, domain);
};

it('shares, and maps classed by their own values, have that many classes', () => {
	for (const unit of ['percent', 'percent_0_100', 'score_0_100'])
		expect(breaksOf(unit)).toHaveLength(6);
	expect(PERCENT_BREAKS).toEqual(breaksOf('percent'));
	expect(classify(VALUES, DEFAULT_CLASSIFICATION)).toHaveLength(6);
	const areas = VALUES.map((value) => ({
		id: '',
		name: '',
		value,
		beyond: false,
		people: 1,
		analysedShare: 1
	}));
	expect(areaScale(areas, 'people_per_km2', () => ['#000']).breaks).toHaveLength(6);
});

it('a scale whose classes have a meaning keeps its five', () => {
	// A limit on 0.2, a middle on 0, a class for each value from 1 to 5.
	expect(breaksOf('ndvi')).toHaveLength(4);
	expect(breaksOf('z_score', [-6, 6])).toHaveLength(4);
	expect(breaksOf(null, [0.5, 5.5])).toEqual([1.5, 2.5, 3.5, 4.5]);
});
