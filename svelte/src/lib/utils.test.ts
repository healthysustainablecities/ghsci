import { describe, expect, test } from 'vitest';
import { compact, formatBytes, formatNumber } from './utils';

describe('locale-aware formatters', () => {
	test('uses the application locale rather than the host default', () => {
		expect(formatNumber(1234.5, { maximumFractionDigits: 1 })).toBe('1,234.5');
	});

	test('keeps byte and compact formats bounded and readable', () => {
		expect(formatBytes(1536)).toBe('1.5 KB');
		expect(compact(3400)).toBe('3.4k');
		expect(compact(Number.NaN)).toBe('—');
	});
});
