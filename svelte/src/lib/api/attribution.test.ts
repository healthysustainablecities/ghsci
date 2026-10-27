import { describe, expect, it, vi } from 'vitest';

vi.mock('#lib/api/client.js', () => ({ api: { GET: vi.fn() } }));
import { creditHtml, type Credit } from './attribution';

const words = { licence: 'licence', licenceNotStated: 'licence not stated' };

function credit(over: Partial<Credit>): Credit {
	return {
		role: 'gtfs',
		name: 'Buses',
		attribution: 'Buses',
		licence: 'licence not stated',
		licence_stated: false,
		licence_url: null,
		notice: null,
		doi: null,
		url: null,
		...over
	};
}

describe('creditHtml', () => {
	it('credits OpenStreetMap with links to its copyright page and licence', () => {
		const osm = credit({
			role: 'osm',
			attribution: '© OpenStreetMap contributors',
			licence: 'ODbL-1.0',
			licence_stated: true,
			licence_url: 'https://opendatacommons.org/licenses/odbl/1-0/',
			url: 'https://www.openstreetmap.org/copyright'
		});
		expect(creditHtml(osm, words)).toBe(
			'<a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">© OpenStreetMap contributors</a>' +
				' (<a href="https://opendatacommons.org/licenses/odbl/1-0/" target="_blank" rel="noopener noreferrer">ODbL-1.0</a>)'
		);
	});

	it('says a licence that is not stated is not stated', () => {
		expect(creditHtml(credit({}), words)).toBe('Buses (licence not stated)');
	});

	it('names a licence that is only an address by the word', () => {
		const url = 'https://dati.comune.milano.it/licence';
		const html = creditHtml(
			credit({ attribution: 'ATM', licence: url, licence_stated: true, licence_url: url }),
			words
		);
		expect(html).toBe(
			`ATM (<a href="${url}" target="_blank" rel="noopener noreferrer">licence</a>)`
		);
	});

	it('escapes every word and links only an https address', () => {
		const html = creditHtml(
			credit({
				attribution: '<img src=x onerror=alert(1)> & "Co"',
				url: 'javascript:alert(1)',
				licence: 'Public transit feed (see provider terms)',
				licence_stated: true,
				licence_url: 'http://www.guaguas.com/terms'
			}),
			words
		);
		expect(html).toBe(
			'&lt;img src=x onerror=alert(1)&gt; &amp; &quot;Co&quot; (Public transit feed (see provider terms))'
		);
		expect(html).not.toContain('<');
	});
});
