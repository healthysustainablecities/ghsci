import type { JsonSchema } from './schemaConverter';

// Shared read-only helpers for walking the live Pydantic schema (used by the uiSchema mapper and
// the advanced-field split). Keeping them in one place avoids two copies drifting apart.

/** The `$ref` a property points at — directly, or through a Pydantic `Optional[...]` anyOf. */
export function refOf(prop: JsonSchema | undefined): string | undefined {
	if (!prop) return undefined;
	if (typeof prop.$ref === 'string') return prop.$ref;
	const anyOf = prop.anyOf;
	if (Array.isArray(anyOf)) {
		for (const branch of anyOf) {
			const ref = (branch as JsonSchema | undefined)?.$ref;
			if (typeof ref === 'string') return ref;
		}
	}
	return undefined;
}

/** The final `$defs` name a property references (e.g. `Threshold`), if any. */
export const refName = (prop: JsonSchema | undefined): string | undefined =>
	refOf(prop)?.split('/').pop();

/** Resolve a top-level section property to its object definition (following one `$ref`). */
export function sectionDef(full: JsonSchema, section: string): JsonSchema | undefined {
	const prop = (full.properties as Record<string, JsonSchema> | undefined)?.[section];
	const name = refName(prop);
	if (name) return (full.$defs as Record<string, JsonSchema> | undefined)?.[name];
	return prop;
}
