<script lang="ts">
	import type { Component, Snippet } from 'svelte';
	import { Settings } from '@lucide/svelte';
	import { Button } from '$lib/components/ui/button';

	export type ProjectHomeMetaChip = {
		label: string;
		icon?: Component;
		mono?: boolean;
	};

	let {
		name,
		description = '',
		meta = [],
		settingsHref = '/settings/general',
		onswitch,
		children
	}: {
		name: string;
		description?: string;
		meta?: ProjectHomeMetaChip[];
		settingsHref?: string;
		onswitch: () => void;
		children?: Snippet;
	} = $props();
</script>

<header class="space-y-5">
	<div class="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
		<div class="min-w-0 space-y-2">
			<span class="text-xs font-semibold tracking-wider text-emerald-500 uppercase">Project</span>
			<h1 class="text-foreground truncate text-3xl font-extrabold tracking-tight md:text-4xl">
				{name || 'Unnamed Project'}
			</h1>
			{#if description}
				<p class="text-muted-foreground max-w-2xl text-sm">{description}</p>
			{/if}
		</div>
		<div class="flex shrink-0 items-center gap-2">
			<Button variant="outline" href={settingsHref}>
				<Settings class="size-4" />
				Settings
			</Button>
			<Button variant="ghost" onclick={onswitch}>Switch project</Button>
		</div>
	</div>

	{#if meta.length}
		<div class="flex flex-wrap gap-2">
			{#each meta as item (item.label)}
				{@const Icon = item.icon}
				<span
					class="bg-muted/40 text-muted-foreground inline-flex h-7 items-center gap-1.5 rounded-lg border px-2.5 text-xs"
				>
					{#if Icon}
						<Icon class="size-3.5" />
					{/if}
					<span class:font-mono={item.mono} class:uppercase={item.mono}>
						{item.label}
					</span>
				</span>
			{/each}
		</div>
	{/if}

	{#if children}
		{@render children()}
	{/if}
</header>
