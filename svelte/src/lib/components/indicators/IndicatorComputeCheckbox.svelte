<script lang="ts">
	// The per-indicator "compute this indicator" enable control: a styled checkbox
	// wired to config.indicators.disabled (unchecked ⇒ slug listed in `disabled`,
	// skipped when running). Keyed by slug.
	import { projectStore, type IndicatorsCfg } from '#lib/stores/project.svelte.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import * as m from '#lib/paraglide/messages.js';

	let { slug }: { slug: string } = $props();

	// Seed the section for drafts created before it existed.
	if (!projectStore.config.indicators) {
		projectStore.config.indicators = { overrides: {}, disabled: [] };
	}
	const cfg = $derived(projectStore.config.indicators as IndicatorsCfg);
	const enabled = $derived(!cfg.disabled.includes(slug));

	function setEnabled(on: boolean): void {
		cfg.disabled = on
			? cfg.disabled.filter((s) => s !== slug)
			: cfg.disabled.includes(slug)
				? cfg.disabled
				: [...cfg.disabled, slug];
	}
</script>

<Checkbox
	checked={enabled}
	onCheckedChange={setEnabled}
	aria-label={m.indicator_compute()}
	title={m.indicator_compute()}
/>
