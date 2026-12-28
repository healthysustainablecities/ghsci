<script lang="ts">
	// What is needed less often, folded under one line. The browser's own <details>.
	import type { Snippet } from 'svelte';
	import * as m from '#lib/paraglide/messages.js';

	let {
		title = m.settings_advanced(),
		open = $bindable(false),
		children
	}: { title?: string; open?: boolean; children: Snippet } = $props();
</script>

<details bind:open class="border-t pt-3">
	<summary
		class="text-muted-foreground hover:text-foreground marker:text-muted-foreground cursor-pointer text-sm font-medium"
	>
		{title}
	</summary>
	<div class="mt-3 space-y-4">
		{@render children()}
	</div>
</details>
