<script lang="ts">
	// Level 1 of the run status, what the chip opens. The chip already says the
	// state, so there is no title here; each control appears once on the page:
	//   the state's action → on the chip (in here only on a phone's sheet)
	//   one phase again    → the ↻ on that phase's row
	//   newer source data  → this footer, once a run exists and nothing runs
	//   everything else    → the run log
	import {
		ArrowRight,
		Circle,
		CircleCheck,
		CircleX,
		RotateCw,
		TriangleAlert
	} from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import type { RunAsk, RunStatus, RunStatusSource } from '#lib/workflow/runStatus.js';
	import type { Condition } from '#lib/workflow/vocabulary.js';
	import { formatElapsed } from './model';
	import RunNotifySwitch from './RunNotifySwitch.svelte';

	let {
		source,
		status,
		primary = null,
		onOpenLog
	}: {
		source: RunStatusSource;
		status: RunStatus;
		/** Only where the chip carrying it is not on screen (the phone's sheet). */
		primary?: RunAsk | null;
		onOpenLog: () => void;
	} = $props();

	const running = $derived(source.running);
	const locked = $derived(status.actionsLocked);
	const byKey = $derived(new Map(source.phases.map((phase) => [phase.key, phase])));
	const lastEnd = $derived(
		source.phases
			.map((phase) => phase.completedAt ?? '')
			.filter(Boolean)
			.sort()
			.at(-1)
	);
	const ago = $derived(lastEnd ? formatElapsed(lastEnd, source.now) : null);
	const failed = $derived(source.phases.find((phase) => phase.status === 'failed'));
	const failedSteps = $derived(
		source.phases.flatMap((phase) => phase.tasks?.filter((task) => task.error) ?? [])
	);
	const affected = $derived(
		source.setup ? m.run_setup_required({ setting: source.setup.label }) : source.affected
	);

	const ICON: Record<Condition, typeof Circle> = {
		ok: CircleCheck,
		error: CircleX,
		attention: TriangleAlert,
		busy: Circle,
		none: Circle
	};
</script>

<div class="w-72 max-w-full space-y-3 text-sm">
	{#if source.notice}
		<p class="bg-muted text-muted-foreground rounded-md px-2.5 py-2 text-xs">
			{source.notice.text}
		</p>
	{/if}
	<ul class="-mx-1 space-y-0.5">
		{#each status.track as cell (cell.key)}
			{@const Icon = ICON[cell.condition]}
			{@const phase = byKey.get(cell.key)}
			{@const rerun =
				phase?.action && !running && !locked && source.onPhaseAction ? phase.action : null}
			<li class="group/phase hover:bg-accent/60 flex h-8 items-center gap-2 rounded-md px-1">
				{#if cell.condition === 'busy'}
					<Spinner class="size-4 shrink-0 {conditionTextClass('busy')}" aria-hidden="true" />
				{:else}
					<Icon class="size-4 shrink-0 {conditionTextClass(cell.condition)}" aria-hidden="true" />
				{/if}
				<span class="min-w-0 flex-1 truncate">{cell.name}</span>
				<span class="text-muted-foreground shrink-0 text-xs tabular-nums">
					{cell.status && cell.condition !== 'ok' ? cell.status : cell.meta}
				</span>
				{#if rerun && phase}
					<!-- Hidden until the row is hovered or focused; always shown on touch. -->
					<Button
						variant="ghost"
						size="icon-sm"
						class="size-6 opacity-0 group-focus-within/phase:opacity-100 group-hover/phase:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100"
						disabled={rerun.disabled}
						aria-label={rerun.label}
						title={[rerun.label, rerun.hint].filter(Boolean).join('. ')}
						onclick={() => void source.onPhaseAction?.(phase.key)}
					>
						<RotateCw class="size-3.5" aria-hidden="true" />
					</Button>
				{/if}
			</li>
		{/each}
	</ul>

	{#if failedSteps.length && !running}
		<div class="bg-destructive/10 text-destructive space-y-1 rounded-md px-2.5 py-2 text-xs">
			{#each failedSteps as step (step.key)}
				<p><span class="font-medium">{step.label}:</span> {step.error}</p>
			{/each}
		</div>
	{:else if failed && !running}
		<p class="bg-destructive/10 text-destructive rounded-md px-2.5 py-2 text-xs">
			{failed.error ?? m.run_phase_stopped({ phase: failed.label })}
		</p>
	{:else if affected && !running}
		<p class="text-muted-foreground text-xs">{affected}</p>
	{/if}

	{#if primary?.kind === 'link'}
		<Button class="w-full" href={primary.href}>{m.run_finish_setup()}</Button>
	{:else if primary}
		<Button
			class="w-full"
			variant={primary.kind === 'cancel' ? 'outline' : 'default'}
			disabled={primary.disabled}
			onclick={() => void source.onAction?.()}
		>
			{primary.label}
		</Button>
	{/if}

	{#if running}
		<RunNotifySwitch />
	{/if}

	<div class="text-muted-foreground flex items-center gap-1 border-t pt-2 text-xs">
		<span class="min-w-0 flex-1 truncate">
			{!running && ago ? m.run_ago({ time: ago }) : ''}
		</span>
		{#if source.onCheckForUpdates && !running && !locked && ago}
			<Button
				size="sm"
				variant="ghost"
				class="h-7 px-2 text-xs"
				title={m.run_check_updates_hint()}
				onclick={() => void source.onCheckForUpdates?.()}
			>
				{m.run_check_updates()}
			</Button>
		{/if}
		<Button size="sm" variant="ghost" class="h-7 px-2 text-xs" onclick={onOpenLog}>
			{m.run_log()}
			<ArrowRight class="size-3" aria-hidden="true" />
		</Button>
	</div>
</div>
