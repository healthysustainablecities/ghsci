<script lang="ts">
	import { FieldError } from '#lib/components/ui/field-error/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import * as m from '#lib/paraglide/messages.js';

	// The map projection (backend: project_config.metric_crs). Empty = the study
	// area's UTM zone. A code the backend would reject is never stored, so the
	// draft stays runnable; the field says so instead, and goes back to the stored
	// code on leaving. Controlled: the typed text lives only while editing.
	// `utmCrs` is that zone (the region preview's `utm_crs`), named in the hint as
	// the code to type: a projection that stretches distances in the study area,
	// such as Web Mercator away from the equator, is refused when the run starts.
	let { utmCrs = null }: { utmCrs?: string | null } = $props();
	const uid = $props.id();
	const stored = $derived(projectStore.config.metric_crs?.id ?? '');
	let draft = $state<string | null>(null);
	const crsError = $derived(draft !== null && normalizeCrs(draft) === null);
	function normalizeCrs(text: string): string | null {
		const t = text.trim().toUpperCase();
		if (t === '') return '';
		if (/^\d{4,6}$/.test(t)) return `EPSG:${t}`;
		return /^EPSG:\d{4,6}$/.test(t) ? t : null;
	}
	function onCrsInput(text: string) {
		draft = text;
		const code = normalizeCrs(text);
		if (code === null || code === stored) return;
		projectStore.config.metric_crs = code ? { id: code } : null;
	}
</script>

<div class="space-y-1.5">
	<Label for="{uid}-crs">{m.region_projection_label()}</Label>
	<Input
		id="{uid}-crs"
		type="text"
		class="w-48"
		placeholder={m.region_projection_placeholder()}
		autocomplete="off"
		spellcheck="false"
		value={draft ?? stored}
		aria-invalid={crsError ? 'true' : undefined}
		aria-describedby={crsError ? `${uid}-crs-error ${uid}-crs-help` : `${uid}-crs-help`}
		oninput={(e) => onCrsInput(e.currentTarget.value)}
		onblur={() => (draft = null)}
	/>
	<FieldError id="{uid}-crs-error" message={crsError && m.region_projection_invalid()} />
	<p id="{uid}-crs-help" class="text-muted-foreground text-xs">
		{utmCrs ? m.region_projection_hint_zone({ zone: utmCrs }) : m.region_projection_hint()}
	</p>
</div>
