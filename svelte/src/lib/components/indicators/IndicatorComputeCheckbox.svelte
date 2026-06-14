<script lang="ts">
	// The per-indicator "compute this indicator" enable control: a styled checkbox
	// wired to config.indicators.disabled (unchecked ⇒ slug listed in `disabled`,
	// skipped when running). Keyed by slug, so it serves both the modern primary
	// and its legacy twin.
	import { projectStore, type IndicatorsCfg } from '$lib/stores/project.svelte';
	import { Checkbox } from '$lib/components/ui/checkbox';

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
	aria-label="Compute this indicator"
	title="Compute this indicator"
/>
