<script lang="ts">
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import PreferenceSection from './PreferenceSection.svelte';
	import PreferenceRow from './PreferenceRow.svelte';

	const prefs = $derived(prefsStore.prefs);
</script>

<PreferenceSection
	title="Map behavior"
	description="Controls that affect how map geometry responds while you pan and zoom."
>
	<PreferenceRow
		label="Scale symbols with zoom"
		description="Keep points, lines and boundaries legible as you zoom in. Turn this off when you need exact pixel sizes at every zoom level."
	>
		<div class="flex items-center">
			<Switch
				aria-label="Scale symbols with zoom"
				checked={prefs.zoomScaling}
				onCheckedChange={(v) => prefsStore.setZoomScaling(v)}
			/>
		</div>
	</PreferenceRow>
</PreferenceSection>
