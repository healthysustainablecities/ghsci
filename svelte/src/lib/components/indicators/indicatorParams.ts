// Shared helpers for reading an indicator's parameter schema (JSON Schema from
// its Pydantic model) and mapping each property to a UI widget kind. Used by the
// settings editor form and by the row summary ("configurable?" / override count).
import type { IndicatorListItem } from '$lib/api/indicators';

export type PropSchema = {
	type?: string;
	enum?: string[];
	default?: unknown;
	description?: string;
	anyOf?: { type?: string }[];
	// Pydantic emits these for Field(ge=…/le=…); used as native <input> bounds.
	minimum?: number;
	maximum?: number;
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

/** Which widget renders a parameter; `unsupported` (objects/arrays) punts to YAML. */
export function paramKind(p: PropSchema): 'enum' | 'number' | 'boolean' | 'unsupported' {
	if (p.enum) return 'enum';
	if (p.type === 'boolean') return 'boolean';
	const types = [p.type, ...(p.anyOf ?? []).map((a) => a.type)];
	if (types.includes('number') || types.includes('integer')) return 'number';
	return 'unsupported';
}
