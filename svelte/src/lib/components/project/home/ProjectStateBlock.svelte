<script lang="ts" module>
	import type { Condition } from '#lib/workflow/vocabulary.js';

	export type SetupStep = {
		id: string;
		label: string;
		desc: string;
		href: string;
		done: boolean;
		next: boolean;
	};

	/** One of the project's two outputs, at a glance. */
	export type StageSummary = {
		label: string;
		status: string;
		detail: string;
		href: string;
		condition: Condition;
	};
</script>

<script lang="ts">
	import { ArrowRight, Check } from '@lucide/svelte';
	import { conditionDotClass, conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import { cn } from '#lib/utils.js';

	// The project's single current condition, stated once. Exactly one branch of
	// the page's state machine reaches here, so this renders one title, at most one
	// supporting line, and — depending on the branch — either why the outputs went
	// out of date, or the setup steps still to do.
	//
	// What it deliberately does NOT have: a run control (Analysis owns every one)
	// and a progress bar (the workflow bar owns progress; a second bar with a
	// second denominator is what made the old surfaces disagree).
	//
	// `stages` is the glance tier of the two outputs — Shneiderman's overview to
	// Analysis' detail. The counts are the SETTLED ones: `projectIndicatorsQuery`
	// deliberately never polls (watching it made rows flip one at a time mid-run),
	// so during a run the status word goes live and the tally holds until the run
	// lands. Since nothing here animates, a held number can't contradict a moving
	// bar the way the old stage cards did.
	let {
		title,
		detail = '',
		note = '',
		reasons = [],
		steps = [],
		stages = []
	}: {
		title: string;
		detail?: string;
		note?: string;
		reasons?: string[];
		steps?: SetupStep[];
		stages?: StageSummary[];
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

	{#if reasons.length}
		<!-- The API has always sent reason codes and nothing rendered them, so
			 "out of date" was a verdict with no cause. This is the only place in the
			 app that says WHICH change invalidated the results. -->
		<ul class="text-muted-foreground mt-3 space-y-1 text-sm">
			{#each reasons as reason (reason)}
				<li class="flex gap-2">
					<span aria-hidden="true" class="text-muted-foreground/50">—</span>
					<span>{reason}</span>
				</li>
			{/each}
		</ul>
	{/if}

	{#if steps.length}
		<ol class="mt-3 space-y-0.5">
			{#each steps as step (step.id)}
				<li>
					<a
						href={step.href}
						aria-current={step.next ? 'step' : undefined}
						class={'group/row flex items-center gap-3 rounded-lg px-2 py-2 transition-colors ' +
							(step.next ? 'bg-foreground/[0.05] ring-border ring-1' : 'hover:bg-accent')}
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
								class={'block text-sm font-medium ' +
									(step.done ? 'text-muted-foreground line-through' : 'text-foreground')}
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

	{#if stages.length}
		<!-- One divided list, not a row of floating cards: the two outputs are
			 parts of one project state, and bordered boxes said otherwise. -->
		<div class="mt-3 border-t pt-1">
			{#each stages as stage (stage.label)}
				<a
					href={stage.href}
					class="group/stage hover:bg-accent -mx-2 flex items-center justify-between gap-3 rounded-lg px-2 py-1.5 transition-colors"
				>
					<span class="flex min-w-0 items-center gap-3">
						<span class="text-muted-foreground w-24 shrink-0 text-xs font-medium"
							>{stage.label}</span
						>
						<span class="flex min-w-0 items-center gap-1.5">
							<span
								data-slot="status-dot"
								class={cn('size-2 shrink-0 rounded-full', conditionDotClass(stage.condition))}
								aria-hidden="true"
							></span>
							<span class={cn('text-sm font-medium', conditionTextClass(stage.condition))}>
								{stage.status}
							</span>
							{#if stage.detail}
								<span class="text-muted-foreground truncate text-sm tabular-nums">
									· {stage.detail}
								</span>
							{/if}
						</span>
					</span>
					<ArrowRight
						class="text-muted-foreground size-4 shrink-0 transition-transform group-hover/stage:translate-x-0.5"
						aria-hidden="true"
					/>
				</a>
			{/each}
		</div>
	{/if}
</section>
