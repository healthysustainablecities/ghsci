<script lang="ts">
	import { page } from '$app/state';
	import { settingsSections } from '$lib/settings/sections';
	import { cn } from '$lib/utils';
	import type { Snippet } from 'svelte';

	let { children }: { children: Snippet } = $props();
</script>

<div class="mx-auto flex max-w-6xl gap-8 px-6 py-10">
	<nav class="w-52 shrink-0" aria-label="Settings sections">
		<a href="/" class="text-muted-foreground hover:text-foreground mb-4 inline-block text-sm"
			>&larr; GHSCI</a
		>
		<h2 class="text-muted-foreground mb-3 text-xs font-semibold tracking-wide uppercase">
			Settings
		</h2>
		<ul class="space-y-1">
			{#each settingsSections as s (s.slug)}
				{@const href = `/settings/${s.slug}`}
				{@const active = page.url.pathname === href || page.url.pathname.startsWith(href + '/')}
				<li>
					<a
						{href}
						aria-current={active ? 'page' : undefined}
						class={cn(
							'block rounded-md px-3 py-2 text-sm transition-colors',
							active
								? 'bg-accent text-accent-foreground font-medium'
								: 'text-muted-foreground hover:bg-accent/50'
						)}>{s.label}</a
					>
				</li>
			{/each}
		</ul>
	</nav>

	<div class="min-w-0 flex-1">
		{@render children()}
	</div>
</div>
