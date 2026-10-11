<script lang="ts">
	import { Button } from '#lib/components/ui/button/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import ChoroplethPreferences from './ChoroplethPreferences.svelte';
	import MapBehaviorPreferences from './MapBehaviorPreferences.svelte';
</script>

<div class="space-y-6">
	<MapBehaviorPreferences />
	<ChoroplethPreferences />
	<section
		class="bg-card text-card-foreground flex items-center justify-between gap-4 rounded-xl border p-6 shadow-sm"
	>
		<div>
			<div class="text-sm font-medium">{m.map_reset_title()}</div>
			<p class="text-muted-foreground text-sm">{m.map_reset_description()}</p>
		</div>
		<Button variant="outline" size="sm" onclick={() => prefsStore.reset()}
			>{m.map_reset_all()}</Button
		>
	</section>
</div>
