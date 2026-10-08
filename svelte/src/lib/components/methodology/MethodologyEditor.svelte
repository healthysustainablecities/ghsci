<script lang="ts">
	import { Circle, CircleCheck } from '@lucide/svelte';
	import { untrack } from 'svelte';
	import ChoiceGroup, { type Choice } from '#lib/components/settings/ChoiceGroup.svelte';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { settingsHref } from '#lib/nav/paths.js';
	import {
		isLegacyGrid,
		legacyGrid,
		projectStore,
		standardGrid
	} from '#lib/stores/project.svelte.js';

	// The analysis method (backend: project_config.methodology, one project switch
	// resolved to a frozen MethodologyPolicy; each method's results are kept apart).
	// Worded for someone who wants comparable figures, not for a methodologist: what
	// each method is for, and what else legacy figures need.
	const uid = $props.id();
	type Version = 'legacy_v0' | 'v1' | 'legacy_v4_16';

	const current = $derived<Version>(projectStore.config.methodology ?? 'legacy_v4_16');
	const CHOICES = $derived<Choice<Version>[]>([
		{
			value: 'legacy_v4_16',
			label: 'Legacy GHSCI 4.16',
			badge: 'Default',
			badgeVariant: 'ok',
			description:
				"The method of the GHSCI software (global-indicators 4.16). Your population grid, your study area's population and density, and your street network and its intersections come out as legacy GHSCI computes them. Its other rules are being added one at a time."
		},
		{
			value: 'legacy_v0',
			label: 'GHSCI method',
			description:
				"Exact population counts: a grid cell cut by the edge of your study area counts only the people living inside it. Population figures differ slightly from legacy GHSCI's (about 1% in Las Palmas)."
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
			: [])
	]);

	// Legacy figures need legacy GHSCI's grid, so choosing the legacy method moves
	// the project onto it; leaving it moves a legacy grid to the Standard grid, and
	// leaves any other grid the user chose alone.
	function choose(v: Version) {
		const cfg = projectStore.config;
		cfg.methodology = v;
		const legacy = v === 'legacy_v4_16';
		if (legacy !== isLegacyGrid(cfg.aggregation)) {
			cfg.aggregation = legacy ? legacyGrid() : standardGrid();
		}
	}
	const onLegacyGrid = $derived(isLegacyGrid(projectStore.config.aggregation));

	// The map projection (backend: project_config.metric_crs). Empty = the study
	// area's UTM zone. A code the backend would reject is never stored, so the
	// draft stays runnable; the field says so instead.
	let crsText = $state(projectStore.config.metric_crs?.id ?? '');
	let crsError = $state(false);
	// Follow the stored value (another tab, a project switch) without fighting the
	// typing: a keystroke re-runs this only when it stores a new code, and then the
	// text already matches.
	$effect(() => {
		const stored = projectStore.config.metric_crs?.id ?? '';
		untrack(() => {
			if (stored !== normalizeCrs(crsText)) {
				crsText = stored;
				crsError = false;
			}
		});
	});
	function normalizeCrs(text: string): string | null {
		const t = text.trim().toUpperCase();
		if (t === '') return '';
		if (/^\d{4,6}$/.test(t)) return `EPSG:${t}`;
		return /^EPSG:\d{4,6}$/.test(t) ? t : null;
	}
	function onCrsInput(text: string) {
		crsText = text;
		const code = normalizeCrs(text);
		crsError = code === null;
		if (code === null || code === (projectStore.config.metric_crs?.id ?? '')) return;
		projectStore.config.metric_crs = code ? { id: code } : null;
	}
</script>

<div class="space-y-6">
	<div class="space-y-3">
		<div class="space-y-1">
			<p id="{uid}-method" class="text-sm font-semibold tracking-wide">Analysis method</p>
			<p id="{uid}-method-hint" class="text-muted-foreground text-sm">
				Changing it recalculates every result on your next run. Each method's results are kept
				apart.
			</p>
		</div>
		<ChoiceGroup
			value={current}
			onValueChange={choose}
			choices={CHOICES}
			labelledby="{uid}-method"
			describedby="{uid}-method-hint"
		/>
		{#if current === 'legacy_v4_16'}
			<div class="space-y-2 rounded-lg border p-3 text-sm">
				<p>
					It counts your study area's population as legacy GHSCI does: every grid cell that touches
					the area counts in full, and the density is a whole number. It also draws the buffer
					around the area with the corner shape legacy GHSCI used, and builds the street network as
					legacy GHSCI did, which decides where the walking sample points sit along each street and
					drops very short dead-end streets. Street intersections are then counted on that network,
					as legacy GHSCI counts them. A very large region is refused for now.
				</p>
				<p class="flex items-start gap-2">
					{#if onLegacyGrid}
						<CircleCheck aria-hidden="true" class="text-ok mt-0.5 size-4 shrink-0" />
					{:else}
						<Circle aria-hidden="true" class="text-muted-foreground mt-0.5 size-4 shrink-0" />
					{/if}
					<span>
						<span class="sr-only">{onLegacyGrid ? 'Done:' : 'To do:'}</span>
						Legacy figures also need legacy GHSCI's 100 m grid ·
						<a
							class="underline underline-offset-2"
							href={settingsHref(projectStore.id, 'aggregation')}>Aggregation</a
						>
					</span>
				</p>
			</div>
		{/if}
	</div>

	<div class="space-y-2">
		<Label for="{uid}-crs" class="text-sm font-semibold tracking-wide">Map projection</Label>
		<Input
			id="{uid}-crs"
			type="text"
			class="w-48"
			placeholder="Automatic"
			autocomplete="off"
			spellcheck="false"
			value={crsText}
			aria-invalid={crsError ? 'true' : undefined}
			aria-describedby={crsError ? `${uid}-crs-error ${uid}-crs-help` : `${uid}-crs-help`}
			oninput={(e) => onCrsInput(e.currentTarget.value)}
		/>
		{#if crsError}
			<p id="{uid}-crs-error" class="text-destructive text-xs">
				Enter an EPSG code such as EPSG:5635, or leave it empty.
			</p>
		{/if}
		<p id="{uid}-crs-help" class="text-muted-foreground text-xs">
			The projection distances and the 100 m grid are measured in. Empty uses your study area's UTM
			zone. To reproduce a legacy GHSCI study, enter the code that study used (EPSG:5635 for Las
			Palmas).
		</p>
	</div>
</div>
