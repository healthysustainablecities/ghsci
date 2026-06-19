<script lang="ts">
	import type { Component } from 'svelte';
	import { ArrowRight, Calculator, Map } from '@lucide/svelte';
	import { cn } from '$lib/utils';

	export type ProjectStatusCard = {
		key: 'map' | 'indicators';
		title: string;
		href: string;
		icon: Component;
		status?: string;
		statusDot?: string;
		value?: string;
		detail: string;
		actionLabel: string;
		progress?: number | null;
	};

	let {
		mapStatus,
		indicatorStatus
	}: {
		mapStatus: Omit<ProjectStatusCard, 'key' | 'icon' | 'title'>;
		indicatorStatus: Omit<ProjectStatusCard, 'key' | 'icon' | 'title'>;
	} = $props();

	const cards = $derived<ProjectStatusCard[]>([
		{ key: 'map', title: 'Map layers', icon: Map, ...mapStatus },
		{ key: 'indicators', title: 'Indicators', icon: Calculator, ...indicatorStatus }
	]);
</script>

<section class="grid gap-3 md:grid-cols-2" aria-label="Project status">
	{#each cards as card (card.key)}
		{@const Icon = card.icon}
		<a
			href={card.href}
			class="group bg-card text-card-foreground hover:border-foreground/25 flex min-h-36 flex-col rounded-xl border p-4 transition-colors"
		>
			<div class="text-muted-foreground flex items-center justify-between text-sm font-medium">
				<span class="inline-flex items-center gap-2"><Icon class="size-4" /> {card.title}</span>
			</div>

			{#if card.value}
				<p class="mt-3 text-xl font-bold tabular-nums">{card.value}</p>
			{:else if card.status}
				<div class="mt-3 flex items-center gap-2">
					<span class={cn('size-2 rounded-full', card.statusDot)}></span>
					<span class="text-sm font-semibold">{card.status}</span>
				</div>
			{/if}

			{#if card.progress != null}
				<div class="bg-muted mt-2 h-1.5 w-full overflow-hidden rounded-full">
					<div
						class="h-full rounded-full bg-emerald-500 transition-all"
						style="width: {card.progress}%"
					></div>
				</div>
			{/if}

			<div class="mt-auto flex items-end justify-between gap-3 pt-3">
				<p class="text-muted-foreground text-xs">{card.detail}</p>
				<span class="text-foreground inline-flex shrink-0 items-center gap-1 text-xs font-medium">
					{card.actionLabel}
					<ArrowRight class="size-3.5" />
				</span>
			</div>
		</a>
	{/each}
</section>
