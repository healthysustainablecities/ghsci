import { describe, expect, test } from 'vitest';
import { problemMessage, problemOf, unwrap } from './submit';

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
						{ loc: ['body', 'sources'], msg: 'Field required' }
					]
				}
			})
		).toBe('region is required; sources is required');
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

describe('unwrap', () => {
	test('keeps the problem body on the thrown error, not just its message', () => {
		// The regression this guards: `unwrap` used to throw a bare
		// `new Error(problemMessage(...))`, which discarded `code` and `context`.
		// The picker's "you already have a copy — open it instead" path needs the
		// project id the API sends in that context, so a message-only error turned
		// a recoverable 409 into a dead end.
		const problem = {
			code: 'template_already_instantiated',
			detail: 'template is already instantiated',
			context: { project_id: 'p-existing', project_name: 'Las Palmas' }
		};
		expect(() => unwrap({ error: problem })).toThrow('template is already instantiated');
		try {
			unwrap({ error: problem });
			expect.unreachable('unwrap must throw');
		} catch (error) {
			expect(problemOf(error)?.code).toBe('template_already_instantiated');
			expect(problemOf(error)?.context?.project_id).toBe('p-existing');
		}
	});

	test('reports no problem body for a plain failure', () => {
		expect(problemOf(new Error('offline'))).toBeUndefined();
	});
});
