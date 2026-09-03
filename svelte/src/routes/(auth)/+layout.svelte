<script lang="ts">
	// The (auth) group: login, invite. A bare centred frame — no top bar, no
	// project guard — because these pages must render before any session exists
	// (21_MULTI_USER.md §9.3). The root layout stands its shell and its session
	// gate down on these routes (see isAuthPath), and already provides app.css
	// and the Toaster, so this layout only does layout.
	import type { Snippet } from 'svelte';

	let { children }: { children: Snippet } = $props();
</script>

<!-- The frame centres; the PAGE decides how wide it is. `/invite` is a narrow
	 form and `/login` is a landing page, so a single `max-w-*` here cannot be
	 right for both — it silently squeezed the login layout into 24rem and made
	 its second column overflow the first. -->
<main class="bg-background text-foreground flex min-h-dvh items-center justify-center p-6">
	<div class="w-full">
		{@render children()}
	</div>
</main>
