<script lang="ts">
	// The live per-step checklist for a run in flight: what each stage does and its
	// status. Extracted from the Explore page so the Analysis workspace keeps the
	// detail — a single progress bar says how far along, this says what is actually
	// happening, which is what makes a ~15-minute job tolerable to watch.
	//
	// Done → check, running → spinner (highlighted), pending → dashed circle,
	// failed/cancelled → ✕.
	import { Check, CircleDashed, X } from '@lucide/svelte';
	import { Spinner } from '$lib/components/ui/spinner';
	import { stepDescription } from '$lib/components/explore/pipelineSteps';

	// Statuses that count as "this step is finished".
	const STEP_DONE = new Set(['succeeded', 'failed', 'skipped', 'cancelled']);

	let {
		steps,
		phaseLabel = '',
		currentStep = null,
		done = 0,
		total = 0
	}: {
		steps: ReadonlyArray<{ key: string; label: string; status: string }>;
		/** Which half of the pipeline is running — the ONLY place the internal phase
		 *  names are user-visible. */
		phaseLabel?: string;
		currentStep?: string | null;
		done?: number;
		total?: number;
	} = $props();
</script>

<div class="flex flex-col items-center gap-5 px-6 py-8" data-testid="run-progress-steps">
	<div class="flex flex-col items-center gap-2 text-center">
		<Spinner class="text-muted-foreground size-6" aria-hidden="true" />
		<p class="text-foreground text-sm font-medium">
			Running analysis{#if currentStep}&nbsp;— {currentStep}{/if}
		</p>
		<p class="text-muted-foreground text-xs">
			{#if phaseLabel}{phaseLabel} ·
			{/if}
			{#if total > 0}
				<span class="tabular-nums">{done} of {total} steps complete</span> ·
			{/if}
			updates automatically when it finishes
		</p>
	</div>

	{#if steps.length > 0}
		<ol class="bg-card w-full max-w-md space-y-1 rounded-lg border p-2 text-left">
			{#each steps as step (step.key)}
				{@const isDone = STEP_DONE.has(step.status)}
				{@const isRunning = step.status === 'running'}
				{@const isFailed = step.status === 'failed' || step.status === 'cancelled'}
				<li class="flex items-start gap-3 rounded-md px-2 py-1.5 {isRunning ? 'bg-muted/60' : ''}">
					<span class="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center">
						{#if isRunning}
							<Spinner class="text-foreground size-3.5" aria-hidden="true" />
						{:else if isFailed}
							<X class="text-destructive size-4" />
						{:else if isDone}
							<Check class="size-4 text-emerald-500" />
						{:else}
							<CircleDashed class="text-muted-foreground/50 size-4" />
						{/if}
					</span>
					<span class="min-w-0 flex-1">
						<span
							class="block text-xs font-medium {isRunning
								? 'text-foreground'
								: isDone
									? 'text-foreground/80'
									: 'text-muted-foreground'}"
						>
							{step.label}
						</span>
						{#if stepDescription(step.key)}
							<span class="text-muted-foreground/70 block text-xs">
								{stepDescription(step.key)}
							</span>
						{/if}
					</span>
				</li>
			{/each}
		</ol>
	{/if}
</div>
