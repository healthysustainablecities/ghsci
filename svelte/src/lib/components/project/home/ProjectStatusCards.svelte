<script lang="ts">
	import { ArrowRight, Activity } from '@lucide/svelte';
	import { cn } from '$lib/utils';
	import { Button } from '$lib/components/ui/button';

	// ONE card: dot + status word, detail line, a live progress bar while running, and
	// exactly one action. There used to be two — "Map layers" and "Indicators" — which
	// exposed GHSCI's internal two-run pipeline as the user's mental model and left a
	// permanently-disabled second card reading "Waiting for map layers". The phases are
	// progress detail now, carried in `detail`, never a second destination.
	//
	// The action is a discriminated union so the card can START the run (primary
	// button), link somewhere (view / progress), or show a static hint.
	export type CardAction =
		| { mode: 'start'; label: string }
		| { mode: 'link'; label: string; href: string }
		| { mode: 'hint'; label: string };

	export type ProjectStatusCard = {
		status: string;
		statusDot: string;
		detail: string;
		progress?: number | null;
		action: CardAction;
	};

	let {
		analysisStatus,
		onstart
	}: {
		analysisStatus: ProjectStatusCard;
		onstart: () => void;
	} = $props();
</script>

<section aria-label="Project status">
	<div class="bg-card text-card-foreground flex min-h-36 flex-col rounded-xl border p-4">
		<div class="text-muted-foreground flex items-center justify-between text-sm font-medium">
			<span class="inline-flex items-center gap-2"><Activity class="size-4" /> Analysis</span>
		</div>

		<div class="mt-3 flex items-center gap-2">
			<span class={cn('size-2 rounded-full', analysisStatus.statusDot)}></span>
			<span class="text-sm font-semibold">{analysisStatus.status}</span>
		</div>

		{#if analysisStatus.progress != null}
			<div class="bg-muted mt-2 h-1.5 w-full overflow-hidden rounded-full">
				<div
					class="h-full rounded-full bg-emerald-500 transition-all"
					style="width: {analysisStatus.progress}%"
				></div>
			</div>
		{/if}

		<div class="mt-auto flex items-end justify-between gap-3 pt-3">
			<p class="text-muted-foreground text-xs">{analysisStatus.detail}</p>
			{#if analysisStatus.action.mode === 'start'}
				<Button size="sm" class="shrink-0" onclick={onstart}>{analysisStatus.action.label}</Button>
			{:else if analysisStatus.action.mode === 'link'}
				<a
					href={analysisStatus.action.href}
					class="text-foreground hover:text-foreground/80 inline-flex shrink-0 items-center gap-1 text-xs font-medium"
				>
					{analysisStatus.action.label}
					<ArrowRight class="size-3.5" />
				</a>
			{:else}
				<span class="text-muted-foreground shrink-0 text-xs">{analysisStatus.action.label}</span>
			{/if}
		</div>
	</div>
</section>
