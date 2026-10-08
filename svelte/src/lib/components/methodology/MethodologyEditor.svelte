<script lang="ts">
	import { Circle, CircleCheck } from '@lucide/svelte';
	import ChoiceGroup, { type Choice } from '#lib/components/settings/ChoiceGroup.svelte';
	import { settingsHref } from '#lib/nav/paths.js';
	import { projectStore } from '#lib/stores/project.svelte.js';

	// The analysis method (backend: project_config.methodology, one project switch
	// resolved to a frozen MethodologyPolicy; each method's results are kept apart).
	// Worded for someone who wants comparable figures, not for a methodologist: what
	// each method is for, and, for the legacy one, what else legacy figures need.
	const uid = $props.id();
	type Version = 'legacy_v0' | 'v1' | 'legacy_v4_16';

	const current = $derived<Version>(projectStore.config.methodology ?? 'legacy_v0');
	const CHOICES = $derived<Choice<Version>[]>([
		{
			value: 'legacy_v0',
			label: 'GHSCI method',
			badge: 'Default',
			badgeVariant: 'ok',
			description: 'The method GHSCI uses for new studies.'
		},
		// The reviewed method is not offered yet, but a project already on it keeps
		// its choice visible (the group would otherwise show nothing selected).
		...(current === 'v1'
			? [
					{
						value: 'v1' as const,
						label: 'Reviewed method',
						badge: 'Preview',
						badgeVariant: 'outline' as const,
						description:
							'The GHSCI method with the corrections from its 2026 review. Its figures differ from published GHSCI results.'
					}
				]
			: []),
		{
			value: 'legacy_v4_16',
			label: 'Legacy GHSCI 4.16',
			badge: 'Legacy',
			badgeVariant: 'attention',
			description:
				'Reproduces figures published with the earlier GHSCI software (global-indicators 4.16). Use it only to compare with those figures.'
		}
	]);

	// Legacy figures also depend on the population grid, the rounding and the map
	// projection, which are their own settings: say which are still missing.
	const agg = $derived(projectStore.config.aggregation);
	const legacySteps = $derived([
		{
			slug: 'aggregation',
			done: agg?.method === 'raster_pixels' && agg.resample_m === 100,
			text: "Use legacy GHSCI's 100 m grid",
			where: 'Aggregation'
		},
		{
			slug: 'population',
			done: projectStore.config.population?.round_value === true,
			text: 'Round the population to whole people',
			where: 'Population'
		},
		{
			slug: 'config',
			done: projectStore.config.metric_crs != null,
			text: "Use the legacy study's map projection (metric_crs)",
			where: 'Configuration file'
		}
	]);
</script>

<div class="space-y-3">
	<div class="space-y-1">
		<p id="{uid}-method" class="text-sm font-semibold tracking-wide">Analysis method</p>
		<p id="{uid}-method-hint" class="text-muted-foreground text-sm">
			Changing it recalculates every result on your next run. Each method's results are kept apart.
		</p>
	</div>
	<ChoiceGroup
		value={current}
		onValueChange={(v) => (projectStore.config.methodology = v)}
		choices={CHOICES}
		labelledby="{uid}-method"
		describedby="{uid}-method-hint"
	/>
	{#if current === 'legacy_v4_16'}
		<div class="space-y-2 rounded-lg border p-3 text-sm">
			<p>
				So far it counts your study area's population as legacy GHSCI did: every grid cell that
				touches the area counts in full, and the density is a whole number. It also draws the
				acquisition buffer around the area with the corner shape legacy GHSCI used, which decides
				which streets at the very edge are collected. Legacy's other rules are being added one at a
				time.
			</p>
			<p id="{uid}-steps" class="font-medium">To match legacy figures, also:</p>
			<ul aria-labelledby="{uid}-steps" class="space-y-1.5">
				{#each legacySteps as step (step.slug)}
					<li class="flex items-start gap-2">
						{#if step.done}
							<CircleCheck aria-hidden="true" class="text-ok mt-0.5 size-4 shrink-0" />
						{:else}
							<Circle aria-hidden="true" class="text-muted-foreground mt-0.5 size-4 shrink-0" />
						{/if}
						<span>
							<span class="sr-only">{step.done ? 'Done:' : 'To do:'}</span>
							{step.text} ·
							<a
								class="underline underline-offset-2"
								href={settingsHref(projectStore.id, step.slug)}>{step.where}</a
							>
						</span>
					</li>
				{/each}
			</ul>
		</div>
	{/if}
</div>
