import { expect, test } from 'vitest';
import { TOPIC_KEYS } from '#lib/test/topics.js';
import { indicatorGroups, shortLabel } from './indicatorGroups.js';
import type { PickableMetric } from './indicatorModel.js';

test('shortLabel drops the "Access to" lead-in under the Access heading', () => {
	expect(shortLabel('Access to a fresh food market')).toBe('Fresh food market');
	expect(shortLabel('Access to any public open space')).toBe('Public open space');
	expect(shortLabel('Dense enough for walking')).toBe('Dense enough for walking');
	expect(shortLabel('acceso a un mercado')).toBe('acceso a un mercado');
});

test('the Access topic gets the short chip', () => {
	const metric = {
		key: 'a',
		label: 'a',
		summary: '',
		topic: TOPIC_KEYS['Access to destinations'],
		topicLabel: 'Access to destinations'
	} as unknown as PickableMetric;
	const [group] = indicatorGroups([metric]);
	expect(group.chip).toBe('Access');
	expect(group.label).toBe('Access to destinations');
	expect(group.items).toEqual([metric]);
});
