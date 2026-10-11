<script lang="ts">
	import { page } from '$app/state';
	import { PREFERENCE_GROUPS } from '#lib/components/preferences/registry.js';
	import { cn } from '#lib/utils.js';
</script>

<svelte:head><title>GHSCI — Preferences</title></svelte:head>

<div class="mx-auto flex max-w-6xl gap-8 px-6 py-10">
	<nav class="hidden w-52 shrink-0 lg:block" aria-label="Preference sections">
		<h3 class="text-muted-foreground mb-3 text-xs font-semibold tracking-wide uppercase">
			Preferences
		</h3>
		<ul class="space-y-1">
			{#each PREFERENCE_GROUPS as group (group.id)}
				{@const href = `#${group.id}`}
				{@const active = page.url.hash === href || (!page.url.hash && group.id === 'maps')}
				<li>
					<a
						{href}
						aria-current={active ? 'page' : undefined}
						class={cn(
							'block rounded-md px-3 py-2 text-sm transition-colors',
							active
								? 'bg-primary text-primary-foreground font-medium'
								: 'text-muted-foreground hover:bg-accent hover:text-accent-foreground'
						)}
					>
						{group.label}
					</a>
				</li>
			{/each}
		</ul>
	</nav>

	<div class="min-w-0 flex-1 space-y-6">
		<header>
			<h1 class="text-2xl font-semibold tracking-tight">Preferences</h1>
			<p class="text-muted-foreground mt-1 text-sm">
				App-level settings, saved in this browser unless a section says otherwise. They do not
				change project configuration, snapshots or computed results.
			</p>
		</header>

		<div class="space-y-6">
			{#each PREFERENCE_GROUPS as group (group.id)}
				{@const GroupComponent = group.component}
				<div id={group.id} class="scroll-mt-6">
					<GroupComponent />
				</div>
			{/each}
		</div>
	</div>
</div>
