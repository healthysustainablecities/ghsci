// Shared helpers for reading an indicator's parameter schema (JSON Schema from its Pydantic
// model). `paramProps`/`hasParams` drive the settings row summary + expandability; the schema
// itself is rendered by the schema-driven IndicatorParamForm (@sjsf/form).
import type { IndicatorListItem } from '#lib/api/indicators.js';

export type PropSchema = {
	type?: string;
	enum?: string[];
	default?: unknown;
	description?: string;
	anyOf?: { type?: string }[];
	// Pydantic emits these for Field(ge=…/le=…) / dict[...] params.
	minimum?: number;
	maximum?: number;
	additionalProperties?: unknown;
};

/** The indicator's parameter properties as [name, schema] entries. */
export function paramProps(item: IndicatorListItem): [string, PropSchema][] {
	const schema = (item.parameters_schema ?? {}) as { properties?: Record<string, PropSchema> };
	return Object.entries(schema.properties ?? {});
}

/** Whether the indicator exposes any adjustable parameter. */
export function hasParams(item: IndicatorListItem): boolean {
	return paramProps(item).length > 0;
}

/** Prepare the parameter schema for SJSF: drop dict (`additionalProperties`) params — those
 *  punt to the YAML editor (SJSF would render an empty map editor) — and drop the model-level
 *  title/description/required (the row already names the indicator, and an override is always
 *  partial). Returns the slim object schema plus the names of the punted dict params. */
export function stripDictParams(parametersSchema: unknown): {
	schema: Record<string, unknown>;
	dictParams: string[];
} {
	const props =
		(parametersSchema as { properties?: Record<string, PropSchema> } | undefined)?.properties ?? {};
	const dictParams: string[] = [];
	const kept: Record<string, PropSchema> = {};
	for (const [name, p] of Object.entries(props)) {
		if (p.type === 'object' && p.additionalProperties != null) dictParams.push(name);
		else kept[name] = p;
	}
	return { schema: { type: 'object', additionalProperties: false, properties: kept }, dictParams };
}

/** The `{param: default}` map from a (stripped) parameter schema, for params that declare one.
 *  Merged onto the override on READ so the form shows each param's current effective value. */
export function paramDefaults(schema: Record<string, unknown>): Record<string, unknown> {
	const props = (schema.properties ?? {}) as Record<string, PropSchema>;
	const out: Record<string, unknown> = {};
	for (const [k, p] of Object.entries(props)) if (p.default !== undefined) out[k] = p.default;
	return out;
}

/** The minimal override to STORE: keep only params the user set to a non-empty, NON-default
 *  value (so an "override" means "explicitly different from the published default"). */
export function paramOverride(
	value: Record<string, unknown>,
	defaults: Record<string, unknown>
): Record<string, unknown> {
	const out: Record<string, unknown> = {};
	for (const [k, v] of Object.entries(value)) {
		if (v === '' || v === null || v === undefined) continue;
		if (v === defaults[k]) continue;
		out[k] = v;
	}
	return out;
}
