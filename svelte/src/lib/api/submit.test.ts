import { describe, expect, test } from 'vitest';
import { problemMessage } from './submit';

describe('problemMessage', () => {
	test('prefers the RFC 9457 detail', () => {
		expect(problemMessage({ detail: 'Region could not be resolved: bad WKT' })).toBe(
			'Region could not be resolved: bad WKT'
		);
	});

	test('summarizes pydantic request-validation errors', () => {
		expect(
			problemMessage({ context: { errors: [{ loc: ['region', 'bbox'], msg: 'invalid' }] } })
		).toBe('region.bbox: invalid');
	});

	test('falls back to title, then a default', () => {
		expect(problemMessage({ title: 'Bad Request' })).toBe('Bad Request');
		expect(problemMessage(null)).toBe('Request failed.');
		expect(problemMessage(undefined, 'nope')).toBe('nope');
	});
});
