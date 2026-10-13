// The message catalogue checks (scripts/i18n.mjs): run with
// `node --test 'scripts/*.test.mjs'`, as CI does.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { coverage, loadCatalogue, problems } from './i18n.mjs';

test('the catalogue is sound', () => {
	assert.deepEqual(problems(loadCatalogue()), []);
});

/** A small catalogue: English with two messages, Spanish with what is given. */
function catalogue({
	es = {},
	review = {},
	status = 'preview',
	source = 'm.hello() m.bye()'
} = {}) {
	return {
		base: 'en',
		locales: ['en', 'es'],
		languages: [
			{ tag: 'en', status: 'stable' },
			{ tag: 'es', status }
		],
		messages: { en: { bye: 'Bye', hello: 'Hello {name}' }, es },
		reviews: { en: {}, es: review },
		source
	};
}

test('a translation must keep the English placeholders', () => {
	assert.match(problems(catalogue({ es: { hello: 'Hola {nombre}' } })).join(), /placeholders/);
	assert.deepEqual(problems(catalogue({ es: { hello: 'Hola {name}' } })), []);
});

test('a translation must translate an English message', () => {
	assert.match(problems(catalogue({ es: { extra: 'Extra' } })).join(), /not an English message/);
});

test('a review must be of a translation, approved or draft', () => {
	assert.match(problems(catalogue({ review: { hello: 'approved' } })).join(), /no translation/);
	assert.match(
		problems(catalogue({ es: { bye: 'Adiós' }, review: { bye: 'ok' } })).join(),
		/not approved or draft/
	);
});

test('a status must be one the reviews support', () => {
	const half = { es: { bye: 'Adiós', hello: 'Hola {name}' }, review: { bye: 'approved' } };
	assert.equal(coverage(catalogue(half), 'es').qualifies, 'preview');
	assert.match(problems(catalogue({ ...half, status: 'beta' })).join(), /only support preview/);

	const all = { ...half, review: { bye: 'approved', hello: 'approved' } };
	assert.equal(coverage(catalogue(all), 'es').qualifies, 'stable');
	assert.deepEqual(problems(catalogue({ ...all, status: 'stable' })), []);
	// A draft never counts: machine output does not ship unreviewed.
	const draft = { ...all, review: { bye: 'draft', hello: 'approved' } };
	assert.equal(coverage(catalogue(draft), 'es').approved, 1);
});

test('an English message nobody uses is reported', () => {
	assert.match(problems(catalogue({ source: 'm.hello()' })).join(), /"bye" is never used/);
});

test('a plural keeps the placeholders its English variants use', () => {
	const plural = (one, other) => [
		{
			declarations: ['input count', 'local countPlural = count: plural'],
			selectors: ['countPlural'],
			match: { 'countPlural=one': one, 'countPlural=other': other }
		}
	];
	const withFiles = (es) => {
		const c = catalogue({ es: { files: es }, source: 'm.hello() m.bye() m.files()' });
		const { bye, hello } = c.messages.en;
		c.messages.en = { bye, files: plural('{count} file', '{count} files'), hello };
		return problems(c);
	};
	assert.deepEqual(withFiles(plural('{count} archivo', '{count} archivos')), []);
	assert.match(withFiles(plural('{n} archivo', '{n} archivos')).join(), /placeholders/);
});

test('a catalogue file out of key order is a problem, named with its fix', () => {
	const found = problems(catalogue({ es: { hello: 'Hola {name}', bye: 'Adiós' } }));
	assert.deepEqual(found, [
		'messages/es.json is not sorted by key at "bye": run `npm run i18n -- --sort`'
	]);
	assert.deepEqual(problems(catalogue({ es: { bye: 'Adiós', hello: 'Hola {name}' } })), []);
});
