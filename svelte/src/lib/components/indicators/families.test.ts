import { expect, test } from 'vitest';
import { placed } from '#lib/test/topics.js';
import { metricGroups } from './families.js';

test('metrics in their topics and groups, in the order given', () => {
	const topics = metricGroups([
		placed('food', 'Food market', 'access', 'food_shops'),
		placed('shop', 'Convenience store', 'access', 'food_shops'),
		placed('index', 'Walkability index', 'walkability'),
		placed('density', 'Population density', 'walkability', 'density')
	]);
	expect(
		topics.map(({ topic, label, groups }) => [
			topic,
			label,
			groups.map((group) => [group.label, group.items.map((item) => item.key)])
		])
	).toEqual([
		['access', 'Access', [['Food shops', ['food', 'shop']]]],
		[
			'walkability',
			'Walkability',
			[
				[null, ['index']],
				['Density', ['density']]
			]
		]
	]);
	expect(metricGroups([])).toEqual([]);
});
