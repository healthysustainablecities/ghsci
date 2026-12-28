import { expect, test } from 'vitest';
import { withUnit } from './shareText.js';

test('a value reads with its unit, a percent with its sign', () => {
	expect(withUnit(40, '% with access')).toBe('40.0% with access');
	expect(withUnit(5700, 'people per km²')).toBe('5.7k people per km²');
	expect(withUnit(3, '')).toBe('3');
});
