import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

// The typed-client contract, as a gate: `body: … as never` neutralizes the
// generated client exactly at the write boundary (the drift class the
// 2026-08-31 review measured at 26 casts across 16 files). The ONLY allowed
// site is the documented multipart wrapper — openapi-fetch cannot type
// FormData bodies. A new cast fails here by file name; fix the backend model
// (or add a documented wrapper in #lib/api) instead of widening this list.
const ALLOWED = new Set(['src/lib/api/uploads.ts']);

function* walk(dir: string): Generator<string> {
	for (const entry of readdirSync(dir)) {
		const path = join(dir, entry);
		if (statSync(path).isDirectory()) yield* walk(path);
		else if (/\.(ts|svelte)$/.test(entry) && !/\.test\.ts$/.test(entry)) yield path;
	}
}

describe('typed API client stays typed', () => {
	it('no `as never` body casts outside the documented multipart wrapper', () => {
		const offenders: string[] = [];
		for (const path of walk('src')) {
			const rel = path.replace(/\\/g, '/');
			if (ALLOWED.has(rel)) continue;
			const text = readFileSync(path, 'utf-8');
			if (/ as never\b/.test(text)) offenders.push(rel);
		}
		expect(offenders).toEqual([]);
	});
});
