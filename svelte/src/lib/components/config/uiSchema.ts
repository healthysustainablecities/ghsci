import type { UiSchemaRoot } from '@sjsf/form';

import type { JsonSchema } from './schemaConverter';
import { refName, sectionDef } from './schemaIntrospect';
import ThresholdField from './widgets/ThresholdField.svelte';
import CountrySelectField from './widgets/CountrySelectField.svelte';
import CrsSelectField from './widgets/CrsSelectField.svelte';

// Forward the field's own description to custom widgets. A `$ref` value-object property (e.g.
// `threshold: {$ref: Threshold, title, description}`) loses its sibling title/description under
// draft-07 — they'd fall back to the shared def's generic copy — so the mapper reads them off the
// pre-convert schema and passes them through `ui:options` instead.
declare module '@sjsf/form' {
	interface UiOptions {
		description?: string;
	}
}

// Builds the SJSF uiSchema for a section from the live Pydantic schema — the place GHSCI maps
// schema shapes to custom widgets. Each entry routes a `$defs` type to the field that renders it
// with the app's own component, whether that type is the section itself or one of its properties.
const WIDGET_BY_REF: Record<string, unknown> = {
	Threshold: ThresholdField,
	CountryReference: CountrySelectField,
	CRSReference: CrsSelectField
};

/** A widget entry, carrying the property's own title/description so the widget shows the field's
 *  copy (not the shared `$ref` def's). Omit `prop` for a root section (its ConfigSection titles it). */
function objectFieldUi(widget: unknown, prop?: JsonSchema) {
	const entry: Record<string, unknown> = { 'ui:components': { objectField: widget } };
	const opts: Record<string, unknown> = {};
	if (typeof prop?.title === 'string') opts.title = prop.title;
	if (typeof prop?.description === 'string') opts.description = prop.description;
	if (Object.keys(opts).length) entry['ui:options'] = opts;
	return entry;
}

export function buildSectionUiSchema(full: JsonSchema, section: string): UiSchemaRoot {
	const prop = (full.properties as Record<string, JsonSchema> | undefined)?.[section];

	// 1. The section property is itself a widget-backed type (e.g. country → CountryReference).
	const rootWidget = WIDGET_BY_REF[refName(prop) ?? ''];
	if (rootWidget) return objectFieldUi(rootWidget) as UiSchemaRoot;

	// 2. Otherwise route any of the section's own properties whose type has a widget.
	const props = (sectionDef(full, section)?.properties ?? {}) as Record<string, JsonSchema>;
	const ui: Record<string, unknown> = {};
	for (const [key, p] of Object.entries(props)) {
		const widget = WIDGET_BY_REF[refName(p) ?? ''];
		if (widget) ui[key] = objectFieldUi(widget, p);
		const enumNames = (p['x-ui'] as { enumNames?: string[] } | undefined)?.enumNames;
		// The basic resolver draws every string as text; a named choice is a select.
		if (enumNames)
			ui[key] = { 'ui:components': { stringField: 'enumField' }, 'ui:options': { enumNames } };
	}
	return ui as UiSchemaRoot;
}
