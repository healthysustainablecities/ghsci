import type { Schema } from '@sjsf/form';

import { toFormSchema, type JsonSchema } from './schemaConverter';
import { sectionDef } from './schemaIntrospect';

// Advanced-field disclosure without re-implementing SJSF's object field: a section that has
// `x-ui.advanced` properties is rendered as TWO forms over disjoint key subsets — a basic form
// plus an advanced form the caller wraps in the collapsed `AdvancedSection`. Each form owns only
// its keys (ConfigFormBody's `keys` pick/merge), so they never clobber each other on the shared
// draft object. Sections with no advanced fields return null and render as one form.

function isAdvanced(prop: JsonSchema): boolean {
	const x = (prop as { 'x-ui'?: unknown })['x-ui'];
	return !!x && typeof x === 'object' && (x as { advanced?: unknown }).advanced === true;
}

/** Inline a chosen subset of a section def's properties into a standalone object schema. */
function inlineSchema(full: JsonSchema, def: JsonSchema, keys: string[]): Schema {
	const props = (def.properties ?? {}) as Record<string, JsonSchema>;
	const chosen: Record<string, JsonSchema> = {};
	for (const key of keys) if (props[key]) chosen[key] = props[key];
	const required = ((def.required as string[] | undefined) ?? []).filter((k) => keys.includes(k));
	return toFormSchema({ type: 'object', properties: chosen, required, $defs: full.$defs });
}

/** The whole section inlined as a standalone object schema (no `$defs`-level title/description),
 *  so the route's ConfigSection owns the heading instead of a redundant "XConfig" label. Returns
 *  null when the section isn't a resolvable object (e.g. a bare `$ref` to a widget-backed type). */
export function inlineSection(full: JsonSchema, section: string): Schema | null {
	const def = sectionDef(full, section);
	if (!def?.properties) return null;
	return inlineSchema(full, def, Object.keys(def.properties as Record<string, JsonSchema>));
}

export type SectionForm = { schema: Schema; keys: string[] };

export function splitAdvanced(
	full: JsonSchema,
	section: string
): { basic: SectionForm; advanced: SectionForm } | null {
	const def = sectionDef(full, section);
	const props = (def?.properties ?? {}) as Record<string, JsonSchema>;
	const all = Object.keys(props);
	const advancedKeys = all.filter((key) => isAdvanced(props[key]));
	const basicKeys = all.filter((key) => !advancedKeys.includes(key));
	// No advanced fields, or EVERY field is advanced (nothing to hide it behind) → render whole.
	if (!def || advancedKeys.length === 0 || basicKeys.length === 0) return null;
	return {
		basic: { schema: inlineSchema(full, def, basicKeys), keys: basicKeys },
		advanced: { schema: inlineSchema(full, def, advancedKeys), keys: advancedKeys }
	};
}
