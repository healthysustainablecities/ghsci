import { describe, it, expect } from 'vitest';
import { toFormSchema, sliceSection } from './schemaConverter';

describe('schemaConverter', () => {
	it('converts a 2020-12 schema carrying x-ui + discriminator + nullable $ref without throwing', () => {
		const schema = {
			type: 'object',
			$defs: {
				Foo: {
					type: 'object',
					properties: { n: { type: 'integer', 'x-ui': { advanced: true } } }
				}
			},
			properties: {
				// Pydantic Optional[Model] → nullable $ref
				foo: { anyOf: [{ $ref: '#/$defs/Foo' }, { type: 'null' }] },
				// tagged union → carries the unsupported `discriminator` keyword
				u: { oneOf: [{ $ref: '#/$defs/Foo' }], discriminator: { propertyName: 'kind' } }
			}
		};
		const out = toFormSchema(schema) as Record<string, unknown>;
		const json = JSON.stringify(out);
		const foo = (out.properties as Record<string, { anyOf?: unknown; $ref?: unknown }>).foo;
		expect(foo.anyOf).toBeUndefined(); // Optional[X] collapsed to X (no branch-picker)
		expect(foo.$ref).toBe('#/$defs/Foo'); // kept branch survives
		expect(json).not.toContain('x-ui'); // stripped
		expect(json).not.toContain('discriminator'); // stripped
	});

	it('slices a section subtree carrying its $defs, and the slice converts', () => {
		const full = {
			properties: { poi: { $ref: '#/$defs/PoiConfig' } },
			$defs: { PoiConfig: { type: 'object' } }
		};
		expect(sliceSection(full, 'poi')).toEqual({
			$ref: '#/$defs/PoiConfig',
			$defs: { PoiConfig: { type: 'object' } }
		});
		expect(toFormSchema(sliceSection(full, 'poi'))).toBeTruthy();
	});
});
