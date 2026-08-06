import { convert } from '@sjsf/form/converters/draft-2020-12';
import type { Schema } from '@sjsf/form';

// Pydantic v2 emits JSON Schema 2020-12. SJSF renders draft-07 and ships a 2020-12→07
// converter, but two shapes need handling first (proven empirically against the live
// ProjectConfig schema):
//   - `x-ui`         our UI-hint vendor extension — no converter assigner (it throws); it
//                    belongs in the uiSchema, never the data schema. Strip.
//   - `discriminator` the OpenAPI tagged-union keyword — no assigner. The only one is on
//                    `region`, a bespoke widget, so dropping it is harmless. Strip.
//   - `anyOf:[X,{type:"null"}]`  Pydantic's `Optional[X]`. SJSF renders a bare anyOf as a
//                    generic "option 1 / option 2" branch picker; collapse it to `X` so an
//                    optional field is just a normal input (empty = unset).
// Local `$ref`/`$defs` survive intact.
const STRIP = new Set(['x-ui', 'discriminator']);

function isNull(s: unknown): boolean {
	return !!s && typeof s === 'object' && (s as { type?: unknown }).type === 'null';
}

// Deep-clones (so the caller's schema is never mutated by convert()) while applying the rules above.
function prepare<T>(node: T): T {
	if (Array.isArray(node)) return node.map(prepare) as T;
	if (node && typeof node === 'object') {
		const obj = node as Record<string, unknown>;
		const anyOf = obj.anyOf;
		if (Array.isArray(anyOf) && anyOf.length === 2 && anyOf.some(isNull)) {
			const kept = anyOf.find((s) => !isNull(s)) as Record<string, unknown> | undefined;
			if (kept) {
				// Merge the kept branch with the field's own keys (title/description/default win),
				// dropping `anyOf` and the null branch.
				const merged: Record<string, unknown> = { ...kept };
				for (const [k, v] of Object.entries(obj)) if (k !== 'anyOf') merged[k] = v;
				return prepare(merged) as T;
			}
		}
		const out: Record<string, unknown> = {};
		for (const [k, v] of Object.entries(obj)) if (!STRIP.has(k)) out[k] = prepare(v);
		return out as T;
	}
	return node;
}

export type JsonSchema = Record<string, unknown>;

/** A section's schema slice: its property subtree plus the shared `$defs` its `$ref`s point to.
 *  SJSF treats the passed schema as the root, so the `$defs` must travel with the slice. */
export function sliceSection(full: JsonSchema, key: string): JsonSchema {
	const props = (full.properties ?? {}) as Record<string, JsonSchema>;
	return { ...props[key], $defs: full.$defs };
}

/** Convert a (possibly sliced) Pydantic 2020-12 schema into the draft-07 shape SJSF renders. */
export function toFormSchema(schema: JsonSchema): Schema {
	return convert(prepare(schema)) as Schema;
}
