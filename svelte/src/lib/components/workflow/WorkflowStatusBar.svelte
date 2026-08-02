<script lang="ts">
	import { ChevronRight } from '@lucide/svelte';
	import { buttonVariants } from '$lib/components/ui/button';
	import { Progress } from '$lib/components/ui/progress';
	import { cn } from '$lib/utils';
	import {
		type WorkflowPhaseView,
		workflowStatusDotClass,
		workflowStatusLabel,
		workflowStatusTextClass
	} from './model';

	let {
		title = 'Workflow',
		phases,
		detailsOpen = false,
		onDetailsToggle
	}: {
		title?: string;
		phases: ReadonlyArray<WorkflowPhaseView>;
		detailsOpen?: boolean;
		onDetailsToggle: () => void;
	} = $props();

	const activePhase = $derived(
		phases.find((phase) => ['ready', 'running', 'cancelling'].includes(phase.status)) ?? null
	);
	const activeProgress = $derived(
		activePhase?.tasksTotal
			? ((activePhase.tasksSucceeded ?? 0) / activePhase.tasksTotal) * 100
			: null
	);
</script>

<section
	class="border-border bg-card/95 flex min-h-10 shrink-0 items-center gap-3 border-b px-3 py-1.5"
	aria-label={title}
	data-testid="workflow-status-bar"
>
	<div class="flex min-w-0 flex-1 items-center gap-2.5 overflow-x-auto">
		<ol class="flex min-w-max items-center gap-1.5" aria-label="Workflow phases">
			{#each phases as phase, index (phase.key)}
				<li class="flex items-center gap-1.5">
					{#if index > 0}
						<ChevronRight class="text-muted-foreground/40 size-3" aria-hidden="true" />
					{/if}
					<span
						class={`size-2 shrink-0 rounded-full ${workflowStatusDotClass(phase.status)} ${phase === activePhase ? 'animate-pulse ring-2 ring-blue-500/20' : ''}`}
					></span>
					<span class="text-foreground text-[11px] font-medium whitespace-nowrap"
						>{phase.label}</span
					>
					{#if phase === activePhase}
						<div class="ml-1 flex items-center gap-1.5" aria-label={`${phase.label} progress`}>
							<Progress class="w-16" value={activeProgress} />
							<span class="text-muted-foreground min-w-8 text-[10px] tabular-nums">
								{#if phase.tasksTotal}
									{phase.tasksSucceeded ?? 0}/{phase.tasksTotal}
								{:else}
									Active
								{/if}
							</span>
						</div>
					{:else}
						<span class={`hidden text-[10px] sm:inline ${workflowStatusTextClass(phase.status)}`}>
							{workflowStatusLabel(phase.status)}
						</span>
					{/if}
				</li>
			{/each}
		</ol>
	</div>

	<button
		type="button"
		class={cn(buttonVariants({ variant: 'ghost', size: 'sm' }), 'h-7 shrink-0 gap-1 px-2 text-xs')}
		aria-expanded={detailsOpen}
		aria-controls="workflow-inspector"
		onclick={onDetailsToggle}
	>
		{detailsOpen ? 'Hide details' : 'Details'}
		<ChevronRight
			class={`size-3 transition-transform ${detailsOpen ? 'rotate-180' : ''}`}
			aria-hidden="true"
		/>
	</button>
</section>
