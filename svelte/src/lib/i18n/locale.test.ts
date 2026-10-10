import { describe, expect, it } from 'vitest';
import { matchBrowserLanguage } from './locale';

describe('matchBrowserLanguage', () => {
	const available = ['en', 'es', 'zh-Hant', 'zh', 'pt'];

	it.each([
		[['es-MX'], 'es'],
		[['es-ES', 'en'], 'es'],
		[['en-GB'], 'en'],
		[['pt-BR'], 'pt'],
		// Likely script first: Taiwan and Hong Kong read Traditional Chinese.
		[['zh-TW'], 'zh-Hant'],
		[['zh-HK'], 'zh-Hant'],
		[['zh-CN'], 'zh'],
		// Preference order is the browser's.
		[['fr', 'es'], 'es'],
		[['fr', 'de'], undefined],
		[['not a tag', 'en'], 'en'],
		[[], undefined]
	])('%j → %s', (requested, expected) => {
		expect(matchBrowserLanguage(requested, available)).toBe(expected);
	});

	it('never falls back from Traditional to Simplified Chinese', () => {
		expect(matchBrowserLanguage(['zh-TW'], ['en', 'zh'])).toBeUndefined();
	});

	it('offers only what it is given: a preview language left out is never picked', () => {
		expect(matchBrowserLanguage(['es-ES'], ['en'])).toBeUndefined();
	});
});
