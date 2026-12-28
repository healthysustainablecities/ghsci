<script lang="ts" module>
	export type SetupStep = {
		id: string;
		label: string;
		desc: string;
		href: string;
		done: boolean;
		next: boolean;
	};
</script>

<script lang="ts">
	import { ArrowRight, Check } from '@lucide/svelte';

	// Where the project stands, in one sentence, and the setup steps still to do. No run
	// control (Analysis owns every one), no status and no progress (the top bar's).
	let {
		title,
		detail = '',
		note = '',
		steps = []
	}: {
		title: string;
		detail?: string;
		note?: string;
		steps?: SetupStep[];
	} = $props();
</script>

<!-- Plain, not a card of its own: it sits inside the project card. -->
<section data-testid="project-state" aria-labelledby="project-state-title">
	<div class="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
		<h2 id="project-state-title" class="text-sm font-semibold">{title}</h2>
		{#if note}
			<p class="text-muted-foreground text-xs tabular-nums">{note}</p>
		{/if}
	</div>

	{#if detail}
		<p class="text-muted-foreground mt-1 max-w-2xl text-sm">{detail}</p>
	{/if}

	{#if steps.length}
		<ol class="mt-3 space-y-0.5">
			{#each steps as step (step.id)}
				<li>
					<a
						href={step.href}
						aria-current={step.next ? 'step' : undefined}
						class={[
							'group/row flex items-center gap-3 rounded-lg px-2 py-2 transition-colors',
							step.next ? 'bg-foreground/[0.05] ring-border ring-1' : 'hover:bg-accent'
						]}
					>
						<span class="shrink-0">
							{#if step.done}
								<span
									class="bg-foreground/10 text-foreground inline-flex size-5 items-center justify-center rounded-full"
								>
									<Check class="size-3.5" />
								</span>
							{:else if step.next}
								<span
									class="bg-foreground/10 ring-foreground/25 inline-flex size-5 items-center justify-center rounded-full ring-1"
								>
									<span class="bg-foreground size-1.5 rounded-full"></span>
								</span>
							{:else}
								<span class="border-muted-foreground/30 inline-flex size-5 rounded-full border"
								></span>
							{/if}
						</span>
						<span class="min-w-0 flex-1">
							<span
								class={[
									'block text-sm font-medium',
									step.done ? 'text-muted-foreground line-through' : 'text-foreground'
								]}
							>
								{step.label}
							</span>
							<span class="text-muted-foreground block text-xs">{step.desc}</span>
						</span>
						{#if step.next}
							<ArrowRight
								class="text-muted-foreground size-4 shrink-0 transition-transform group-hover/row:translate-x-0.5"
								aria-hidden="true"
							/>
						{/if}
					</a>
				</li>
			{/each}
		</ol>
	{/if}
</section>
