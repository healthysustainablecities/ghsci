<script lang="ts">
	import { Switch } from '#lib/components/ui/switch/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import PreferenceSection from './PreferenceSection.svelte';
	import PreferenceRow from './PreferenceRow.svelte';

	const prefs = $derived(prefsStore.prefs);
</script>

<PreferenceSection title={m.map_behavior_title()} description={m.map_behavior_description()}>
	<PreferenceRow label={m.scale_symbols()} description={m.scale_symbols_description()}>
		<div class="flex items-center">
			<Switch
				aria-label={m.scale_symbols()}
				checked={prefs.zoomScaling}
				onCheckedChange={(v) => prefsStore.setZoomScaling(v)}
			/>
		</div>
	</PreferenceRow>
</PreferenceSection>
