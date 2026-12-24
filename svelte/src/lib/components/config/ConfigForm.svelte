<script lang="ts">
	import type { Schema } from '@sjsf/form';

	import { lastFailure } from '#lib/api/lastFailure.svelte.js';
	import { configSchemaQuery } from '#lib/api/queries.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import AdvancedSection from '#lib/components/settings/AdvancedSection.svelte';
	import { sliceSection, toFormSchema, type JsonSchema } from './schemaConverter';
	import { buildSectionUiSchema } from './uiSchema';
	import { splitAdvanced, inlineSection } from './sectionSplit';
	import ConfigFormBody from './ConfigFormBody.svelte';
	import * as m from '#lib/paraglide/messages.js';

	// `section` is a top-level ProjectConfig property (e.g. "poi", "open_space"). ConfigForm
	// generates that section's editor from the live Pydantic schema — the single SJSF-aware
	// surface, so the engine stays swappable. Workflow sections (region, sources, …) stay bespoke.
	let { section }: { section: string } = $props();

	// Reuse the shared schema query (TanStack key ['config','schema']) — no extra fetch.
	const schemaQuery = configSchemaQuery();
	const schemaFailure = lastFailure(schemaQuery);

	const full = $derived(schemaQuery.data as JsonSchema | undefined);
	const uiSchema = $derived(full ? buildSectionUiSchema(full, section) : {});
	// A section that IS a widget-backed ref (country → CountryReference) keeps its $ref so the
	// root widget applies; every other (object) section is inlined so the route's ConfigSection
	// owns the heading, not a redundant "XConfig" label.
	const isRootWidget = $derived(!!uiSchema && 'ui:components' in uiSchema);
	// Object sections with x-ui.advanced fields split into basic + collapsed-advanced.
	const split = $derived(full && !isRootWidget ? splitAdvanced(full, section) : null);
	const singleSchema = $derived.by<Schema | undefined>(() => {
		if (!full || split) return undefined;
		const inlined = isRootWidget ? null : inlineSection(full, section);
		return (inlined ?? (toFormSchema(sliceSection(full, section)) as Schema)) as Schema;
	});
</script>

{#if full}
	{#key section}
		<!-- The form keeps its own copy of the section, so a draft that replaces the whole
			 document (the saved one arriving after a reload) starts it again. -->
		{#key projectStore.config}
			{#if split}
				<div class="space-y-4">
					<ConfigFormBody
						{section}
						schema={split.basic.schema}
						keys={split.basic.keys}
						{uiSchema}
					/>
					<AdvancedSection>
						<ConfigFormBody
							{section}
							schema={split.advanced.schema}
							keys={split.advanced.keys}
							{uiSchema}
						/>
					</AdvancedSection>
				</div>
			{:else if singleSchema}
				<ConfigFormBody {section} schema={singleSchema} {uiSchema} />
			{/if}
		{/key}
	{/key}
{:else if schemaFailure.current}
	<p class="text-sm text-destructive">{m.config_schema_failed()}</p>
{:else}
	<Skeleton class="h-48 w-full" />
{/if}
