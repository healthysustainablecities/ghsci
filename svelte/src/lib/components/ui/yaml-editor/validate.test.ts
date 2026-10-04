import { describe, expect, it } from 'vitest';
import { evaluateYaml, makeValidator } from './validate';
import { settingsGuideForConfigPath } from '#lib/settings/readiness.js';

const schema = {
	type: 'object',
	properties: { name: { type: 'string' }, year: { type: 'integer' } },
	required: ['name'],
	additionalProperties: false
};

describe('evaluateYaml', () => {
	it('flags a YAML parse error (parseError true, no value)', () => {
		const r = evaluateYaml('key: [unterminated\n');
		expect(r.parseError).toBe(true);
		expect(r.valid).toBe(false);
		expect(r.value).toBeUndefined();
		expect(r.errors[0]?.message).toBeTruthy();
	});

	it('flags a schema violation with a path (parses, but invalid)', () => {
		const validate = makeValidator(schema);
		const r = evaluateYaml('name: 1\n', validate); // wrong type for `name`
		expect(r.parseError).toBe(false);
		expect(r.valid).toBe(false);
		expect(r.errors.length).toBeGreaterThan(0);
		expect(r.errors[0]).toHaveProperty('path');
		expect(r.errors[0]).toHaveProperty('message');
		expect(r.errors.some((e) => e.path.includes('name'))).toBe(true);
	});

	it('accepts valid YAML matching the schema and returns the parsed value', () => {
		const validate = makeValidator(schema);
		const r = evaluateYaml('name: hello\nyear: 2026\n', validate);
		expect(r.valid).toBe(true);
		expect(r.errors).toEqual([]);
		expect(r.value).toEqual({ name: 'hello', year: 2026 });
	});

	it('without a validator, any parseable YAML is considered valid', () => {
		const r = evaluateYaml('anything: 1\n');
		expect(r.valid).toBe(true);
		expect(r.value).toEqual({ anything: 1 });
	});
});

// The validator reports `instanceLocation` as a `#`-prefixed JSON pointer. These pin
// the normalisation, because the consumer fails SILENTLY without it: a surviving `#`
// makes `parts[0] === '#'`, every section lookup misses, and the config page's
// "N sections to complete" links all point at General instead of the real section.
describe('parsing as PyYAML does', () => {
	it('merges `<<` keys', () => {
		const r = evaluateYaml('base: &b {buffer_m: 1600}\nregion:\n  <<: *b\n  kind: place\n');
		expect(r.value).toEqual({
			base: { buffer_m: 1600 },
			region: { buffer_m: 1600, kind: 'place' }
		});
	});

	it('reads an empty or comment-only document as nothing yet', () => {
		for (const text of ['', '   \n', '# a comment only\n']) {
			expect(evaluateYaml(text)).toEqual({
				value: undefined,
				valid: true,
				errors: [],
				parseError: false
			});
		}
	});

	it('refuses a second document', () => {
		const r = evaluateYaml('a: 1\n---\nb: 2\n');
		expect(r.parseError).toBe(true);
	});

	it('keeps a date-like scalar as the string it is', () => {
		expect(evaluateYaml('when: 2025-01-01\n').value).toEqual({ when: '2025-01-01' });
	});
});

describe('issue paths feed settingsGuideForConfigPath', () => {
	const nested = {
		type: 'object',
		properties: {
			region: {
				type: 'object',
				properties: { kind: { type: 'string' } },
				required: ['kind']
			}
		},
		required: ['region', 'name']
	};

	it('strips the # from a nested pointer', () => {
		const r = evaluateYaml('region:\n  kind: 1\n', makeValidator(nested));
		const paths = r.errors.map((e) => e.path);
		expect(paths).toContain('/region/kind');
		expect(paths.every((p) => !p.startsWith('#'))).toBe(true);
	});

	it('reports a root-level violation as /', () => {
		const r = evaluateYaml('region:\n  kind: place\n', makeValidator(nested)); // `name` missing
		expect(r.valid).toBe(false);
		expect(r.errors.some((e) => e.path === '/')).toBe(true);
	});

	it('resolves to the real settings section, not the fallback', () => {
		const r = evaluateYaml('region:\n  kind: 1\n', makeValidator(nested));
		// Error ORDER is not part of the contract (the host groups over all of them),
		// so select the one under test rather than indexing.
		const issue = r.errors.find((e) => e.path === '/region/kind');
		expect(issue, 'no issue reported at /region/kind').toBeDefined();
		expect(settingsGuideForConfigPath(issue!.path).slug).toBe('region');
	});

	it('reports every violation, not just the first (shortCircuit off)', () => {
		const many = {
			type: 'object',
			properties: { a: { type: 'string' }, b: { type: 'string' } },
			required: ['a', 'b']
		};
		const r = evaluateYaml('a: 1\nb: 2\n', makeValidator(many));
		const located = new Set(r.errors.map((e) => e.path));
		expect(located).toContain('/a');
		expect(located).toContain('/b');
	});

	// NOT tested: that the '2020-12' draft argument takes effect. It is passed because
	// the served schema declares no `$schema` and the library defaults to 2019-09, but
	// no behavioural assertion pins it — cfworker treats both `prefixItems` and
	// array-form `items` identically across the two drafts, so every candidate probe
	// is green either way. Don't add one back without checking it actually flips.
});
