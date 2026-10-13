import { readFileSync, readdirSync } from 'node:fs';
import { expect, test } from 'vitest';
import en from '../../../../../messages/en.json';

// Every Settings page opens with one short line saying what it is for. The
// subtitles used to grow into paragraphs of method detail; the detail belongs in
// the help popover or the docs, not under the page title.
const MAX = 80;
const dir = new URL('.', import.meta.url);

test('every Settings page subtitle is one short line', () => {
	const messages: Record<string, unknown> = en;
	const subtitles: Record<string, string> = {};
	for (const page of readdirSync(dir, { withFileTypes: true })) {
		if (!page.isDirectory()) continue;
		const source = readFileSync(new URL(`${page.name}/+page.svelte`, dir), 'utf-8');
		// written in the page, or a catalogue message
		const literal = /<ConfigSection[^>]*?\sdescription="([^"]*)"/.exec(source)?.[1];
		const key = /<ConfigSection[^>]*?\sdescription=\{m\.(\w+)\(\)\}/.exec(source)?.[1];
		const text = literal ?? (key ? messages[key] : undefined);
		if (typeof text === 'string') subtitles[page.name] = text;
	}
	expect(Object.keys(subtitles).length).toBeGreaterThanOrEqual(12);
	for (const [page, text] of Object.entries(subtitles)) {
		expect(text.length, `${page}: ${text}`).toBeLessThanOrEqual(MAX);
	}
});
