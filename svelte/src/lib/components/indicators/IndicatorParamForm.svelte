<script lang="ts">
	// One indicator's parameter editor, GENERATED from the indicator's own parameter schema by
	// @sjsf/form — a new indicator gets its form for free, with proper field titles and bounds.
	// Bound to config.indicators.overrides[slug] (a partial override dict). Dict params
	// (weights, component_aliases) are excluded and edited via the Config (YAML) tab.
	import { untrack } from 'svelte';
	import { createForm, Form, Content, setFormContext, getValueSnapshot } from '@sjsf/form';
	import { setThemeContext } from '@sjsf/shadcn4-theme';
	import { components } from '#lib/components/config/formComponents.js';

	import { projectStore, type IndicatorsCfg } from '#lib/stores/project.svelte.js';
	import type { IndicatorListItem } from '#lib/api/indicators.js';
	import { toFormSchema, type JsonSchema } from '#lib/components/config/schemaConverter.js';
	import * as formTheme from '#lib/components/config/formTheme.js';
	import { stripDictParams, paramDefaults, paramOverride } from './indicatorParams';
	import * as m from '#lib/paraglide/messages.js';

	let { item }: { item: IndicatorListItem } = $props();

	// Seed the section for drafts created before it existed.
	if (!projectStore.config.indicators) {
		projectStore.config.indicators = { overrides: {}, display: {} };
	}
	const cfg = projectStore.config.indicators as IndicatorsCfg;

	// `item` is fixed for a mounted (expanded) row, so convert the schema once.
	// svelte-ignore state_referenced_locally
	const { schema: rawSchema, dictParams } = stripDictParams(item.parameters_schema);
	const fieldNames = Object.keys(rawSchema.properties as object);
	const formSchema = toFormSchema(rawSchema as JsonSchema);
	const defaults = paramDefaults(rawSchema);

	// Generated fields render through the app's own shadcn (new-york) components.
	setThemeContext({ components });

	// Seed with the existing override; with NO value-bind SJSF merges the schema defaults into its
	// value, so every param shows its effective value (default under any override). A per-slug
	// idPrefix keeps field ids unique across simultaneously-expanded rows.
	// svelte-ignore state_referenced_locally
	const form = createForm({
		...formTheme,
		schema: formSchema,
		idPrefix: `ind-${item.slug}`,
		initialValue: cfg.overrides[item.slug]
	});
	setFormContext(form);

	// Mirror the form value into the override dict: store only params set to a non-default value
	// (an override = "explicitly different from the published default"), pruning an emptied slug.
	// Tracks ONLY the form value; the cfg read/write is untracked so it never re-triggers itself.
	$effect(() => {
		const next = paramOverride(getValueSnapshot(form) as Record<string, unknown>, defaults);
		untrack(() => {
			const cur = cfg.overrides[item.slug];
			const has = Object.keys(next).length > 0;
			if (JSON.stringify(has ? next : null) === JSON.stringify(cur ?? null)) return;
			const rest = { ...cfg.overrides };
			if (has) rest[item.slug] = next;
			else delete rest[item.slug];
			cfg.overrides = rest;
		});
	});
</script>

<div class="space-y-3">
	{#if fieldNames.length > 0}
		<Form>
			<Content />
		</Form>
	{/if}
	{#if dictParams.length > 0}
		<p class="text-muted-foreground text-xs">
			{m.indicator_structured_params({ count: dictParams.length, params: dictParams.join(', ') })}
		</p>
	{/if}
	{#if fieldNames.length === 0 && dictParams.length === 0}
		<p class="text-muted-foreground text-xs">{m.indicator_no_params()}</p>
	{/if}
</div>
