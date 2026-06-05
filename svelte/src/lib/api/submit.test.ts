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

	test('prefers field-level errors over the generic "did not validate" detail', () => {
		// A request_validation_failed carries BOTH the useless generic detail and
		// the actionable field list — the field list must win (the prior bug
		// surfaced the generic message and never reached the field errors).
		expect(
			problemMessage({
				detail: 'The request body did not validate against the expected schema.',
				context: {
					errors: [
						{ loc: ['body', 'region'], msg: 'Field required' },
						{ loc: ['body', 'metric_crs'], msg: 'Field required' }
					]
				}
			})
		).toBe('region is required; metric_crs is required');
	});

	test('drops the body prefix and dedupes repeated field errors', () => {
		expect(
			problemMessage({
				context: {
					errors: [
						{ loc: ['body', 'region'], msg: 'Field required' },
						{ loc: ['body', 'region'], msg: 'Field required' }
					]
				}
			})
		).toBe('region is required');
	});

	test('falls back to title, then a default', () => {
		expect(problemMessage({ title: 'Bad Request' })).toBe('Bad Request');
		expect(problemMessage(null)).toBe('Request failed.');
		expect(problemMessage(undefined, 'nope')).toBe('nope');
	});
});
