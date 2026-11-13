// Guards on src/**/*.css that an ESLint rule can't reach: a stylesheet file,
// not a <style> block inside a component (eslint-rules/no-px-font-size.js and
// no-outline-none.js only see the latter).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { globSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { PX_FONT_SIZE_DECLARATION } from '../eslint-rules/no-px-font-size.js';

const css = readFileSync(new URL('../src/app.css', import.meta.url), 'utf-8');

const cssFiles = globSync('src/**/*.css', { cwd: fileURLToPath(new URL('..', import.meta.url)) });

test('found the project stylesheets (guard against an empty glob passing vacuously)', () => {
	assert.ok(cssFiles.length >= 2, cssFiles.join(', '));
});

for (const file of cssFiles) {
	const contents = readFileSync(new URL(`../${file}`, import.meta.url), 'utf-8');

	test(`${file}: no px font-size declaration (rem sizes only, see eslint-rules/no-px-font-size.js)`, () => {
		assert.equal(PX_FONT_SIZE_DECLARATION.test(contents), false);
	});

	// `outline: none` removes the focus ring entirely, including the
	// forced-colours safety net's own fallback when a declaration's specificity
	// or `!important` beats it — see app.css's forced-colours comment.
	// `ghsci/no-outline-none` (eslint-rules/no-outline-none.js) only sees class
	// tokens, not CSS files like this one.
	test(`${file}: no outline: none declaration (use outline-hidden's pattern instead)`, () => {
		assert.equal(/outline:\s*none/.test(contents), false);
	});
}

test('text-2xs is the 11px (0.6875rem) accessibility floor', () => {
	assert.equal(css.includes('--text-2xs: 0.6875rem'), true);
});
