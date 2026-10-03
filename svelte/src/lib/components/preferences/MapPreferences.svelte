<script lang="ts">
	import { Button } from '#lib/components/ui/button/index.js';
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
			<div class="text-sm font-medium">Reset map preferences</div>
			<p class="text-muted-foreground text-sm">
				Restore palette, classification, layer colors, symbol sizes and opacity to defaults.
			</p>
		</div>
		<Button variant="outline" size="sm" onclick={() => prefsStore.reset()}>Reset all</Button>
	</section>
</div>
