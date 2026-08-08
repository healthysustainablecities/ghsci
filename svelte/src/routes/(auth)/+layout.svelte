<script lang="ts">
	// The (auth) group: login, invite. No top bar, no project guard — these
	// pages must render before any session exists. Same theme + primitives as
	// the rest of the app (21_MULTI_USER.md §9.3), just without the shell.
	import '../../app.css';
	import type { Snippet } from 'svelte';
	import { Toaster } from '$lib/components/ui/sonner';

	let { children }: { children: Snippet } = $props();
</script>

<div class="bg-background text-foreground flex min-h-dvh items-center justify-center p-6">
	<div class="w-full max-w-sm">
		{@render children()}
	</div>
</div>
<Toaster position="bottom-right" closeButton />
