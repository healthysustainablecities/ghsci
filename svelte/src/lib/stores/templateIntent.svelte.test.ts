import { beforeEach, describe, expect, it } from 'vitest';

import { rememberTemplateIntent, safeReturnPath, takeTemplateIntent } from './templateIntent';

const INTENT = {
	templateId: 'las-palmas',
	templateVersion: '1',
	templateHash: 'abc123',
	returnTo: '/'
};

describe('the template a visitor clicked Run on before signing in', () => {
	beforeEach(() => sessionStorage.clear());

	it('survives the sign-in round trip', () => {
		rememberTemplateIntent(INTENT);

		expect(takeTemplateIntent()).toEqual(INTENT);
	});

	it('is one-shot: reading it clears it', () => {
		// Otherwise it re-offers the same project on every later visit to the
		// picker, long after the visitor stopped asking for it.
		rememberTemplateIntent(INTENT);

		expect(takeTemplateIntent()).not.toBeNull();
		expect(takeTemplateIntent()).toBeNull();
	});

	it('carries the version and hash, not just the id', () => {
		// The server 409s an instantiation against a template that changed while
		// the user was signing in. This is what gives it something to compare.
		rememberTemplateIntent(INTENT);

		const restored = takeTemplateIntent();

		expect(restored?.templateVersion).toBe('1');
		expect(restored?.templateHash).toBe('abc123');
	});

	it('ignores a malformed entry rather than throwing', () => {
		sessionStorage.setItem('ghsci:template-intent', 'not json');

		expect(takeTemplateIntent()).toBeNull();
	});

	it('drops an entry missing the fields instantiation needs', () => {
		sessionStorage.setItem('ghsci:template-intent', JSON.stringify({ templateId: 'las-palmas' }));

		expect(takeTemplateIntent()).toBeNull();
	});
});

describe('the return path is validated on the way out, not only in', () => {
	beforeEach(() => sessionStorage.clear());

	it.each([
		['//evil.example/phish', '/'],
		['https://evil.example', '/'],
		['', '/'],
		[null, '/'],
		['/projects/abc', '/projects/abc']
	])('%s -> %s', (candidate, expected) => {
		expect(safeReturnPath(candidate as string | null)).toBe(expected);
	});

	it('sanitizes a protocol-relative path that was stored directly', () => {
		// A browser reads `//evil.example` as another HOST. Validating only on the
		// way in trusts whatever already sits in storage.
		sessionStorage.setItem(
			'ghsci:template-intent',
			JSON.stringify({ ...INTENT, returnTo: '//evil.example' })
		);

		expect(takeTemplateIntent()?.returnTo).toBe('/');
	});
});
