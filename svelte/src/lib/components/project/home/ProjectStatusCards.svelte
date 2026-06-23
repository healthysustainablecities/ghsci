<script lang="ts">
	import type { Component } from 'svelte';
	import { ArrowRight, Calculator, Map } from '@lucide/svelte';
	import { cn } from '$lib/utils';
	import { Button } from '$lib/components/ui/button';

	// One card grammar for both stages: dot + status word, count subtitle, a live progress
	// bar while running, and exactly one action. The action is a discriminated union so a
	// card can START the next run (primary button), link somewhere (view / progress), or
	// show a static hint (a stage blocked by the one above it).
	export type CardAction =
		| { mode: 'start'; label: string }
		| { mode: 'link'; label: string; href: string }
		| { mode: 'hint'; label: string };

	export type ProjectStatusCard = {
		key: 'map' | 'indicators';
		title: string;
		icon: Component;
		status: string;
		statusDot: string;
		detail: string;
		progress?: number | null;
		action: CardAction;
	};

	let {
		mapStatus,
		indicatorStatus,
		onstart
	}: {
		mapStatus: Omit<ProjectStatusCard, 'key' | 'icon' | 'title'>;
		indicatorStatus: Omit<ProjectStatusCard, 'key' | 'icon' | 'title'>;
		// Only one `start` action is ever visible (map frontier XOR indicators frontier),
		// so a single callback serves both cards.
		onstart: () => void;
	} = $props();

	const cards = $derived<ProjectStatusCard[]>([
		{ key: 'map', title: 'Map layers', icon: Map, ...mapStatus },
		{ key: 'indicators', title: 'Indicators', icon: Calculator, ...indicatorStatus }
	]);
</script>

<section class="grid gap-3 md:grid-cols-2" aria-label="Project status">
	{#each cards as card (card.key)}
		{@const Icon = card.icon}
		<div class="bg-card text-card-foreground flex min-h-36 flex-col rounded-xl border p-4">
			<div class="text-muted-foreground flex items-center justify-between text-sm font-medium">
				<span class="inline-flex items-center gap-2"><Icon class="size-4" /> {card.title}</span>
			</div>

			<div class="mt-3 flex items-center gap-2">
				<span class={cn('size-2 rounded-full', card.statusDot)}></span>
				<span class="text-sm font-semibold">{card.status}</span>
			</div>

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
				{#if card.action.mode === 'start'}
					<Button size="sm" class="shrink-0" onclick={onstart}>{card.action.label}</Button>
				{:else if card.action.mode === 'link'}
					<a
						href={card.action.href}
						class="text-foreground hover:text-foreground/80 inline-flex shrink-0 items-center gap-1 text-xs font-medium"
					>
						{card.action.label}
						<ArrowRight class="size-3.5" />
					</a>
				{:else}
					<span class="text-muted-foreground shrink-0 text-xs">{card.action.label}</span>
				{/if}
			</div>
		</div>
	{/each}
</section>
