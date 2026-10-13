<script lang="ts">
	// Collapsed-by-default disclosure for advanced (x-ui.advanced) settings.
	// ponytail: native <details> — free collapse/toggle/keyboard/a11y, no JS state.
	// No upgrade path: a native element has no ceiling to outgrow.
	import type { Snippet } from 'svelte';
	import * as m from '#lib/paraglide/messages.js';

	let { title = m.settings_advanced(), children }: { title?: string; children: Snippet } = $props();
</script>

<details class="border-t pt-3">
	<summary
		class="text-muted-foreground hover:text-foreground marker:text-muted-foreground cursor-pointer text-sm font-medium"
	>
		{title}
	</summary>
	<div class="mt-3 space-y-4">
		{@render children()}
	</div>
</details>
