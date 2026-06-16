import { describe, expect, it } from 'vitest';
import { evaluateYaml, makeValidator } from './validate';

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
