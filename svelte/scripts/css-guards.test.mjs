// Guards on src/app.css that an ESLint rule can't reach: the stylesheet
// itself, not a <style> block inside a component.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { PX_FONT_SIZE_DECLARATION } from '../eslint-rules/no-px-font-size.js';

const css = readFileSync(new URL('../src/app.css', import.meta.url), 'utf-8');

test('no px font-size declaration (rem sizes only, see eslint-rules/no-px-font-size.js)', () => {
	assert.equal(PX_FONT_SIZE_DECLARATION.test(css), false);
});

test('text-2xs is the 11px (0.6875rem) accessibility floor', () => {
	assert.equal(css.includes('--text-2xs: 0.6875rem'), true);
});
