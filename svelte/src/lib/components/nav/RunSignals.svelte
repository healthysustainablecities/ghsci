<script lang="ts">
	// What a run says outside the page that shows it: the browser tab's title and
	// icon, a desktop notification when asked for, and a word when you come back.
	// Renders nothing; mounted once, beside the poll that feeds workflowActivity.
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import type { WorkflowState } from '#lib/api/workflow.js';
	import { formatElapsed } from '#lib/components/workflow/model.js';
	import { runView } from '#lib/components/workflow/runView.js';
	import { projectSectionHref } from '#lib/nav/sections.js';
	import * as m from '#lib/paraglide/messages.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { currentRun } from '#lib/workflow/currentRun.svelte.js';
	import { workflowActivity } from '#lib/workflow/activity.svelte.js';
	import { runNotify } from '#lib/workflow/notify.svelte.js';
	import { fromSummary, type RunProgress } from '#lib/workflow/progress.js';

	/** `partial`: it finished and left something out. */
	type Ended = { ok: boolean; partial: boolean; took: string };

	// A run that ended while the tab was hidden, until the tab is seen again.
	let unseen = $state<Ended | null>(null);

	// The route sets its own <title>; the run only prefixes it. The prefix laid
	// last is remembered and taken off before the next one goes on, whatever it
	// says ("(En curso) " has a space a pattern would have to foresee).
	let applied = '';
	function prefixTitle(prefix: string): void {
		const base =
			applied && document.title.startsWith(applied)
				? document.title.slice(applied.length)
				: document.title;
		applied = prefix;
		if (document.title !== prefix + base) document.title = prefix + base;
	}

	/** The pill's words for a run going: its phase and that phase's count. */
	function runPrefix(progress: RunProgress): string {
		// Before its phases are listed there is none to name.
		if (progress.fraction === null) return `(${m.run_tab_running()}) `;
		const state = workflowActivity.state;
		const phases = (state?.phases ?? []).map(fromSummary);
		const cancelling = state?.status === 'cancelling';
		if (state?.waiting_reason && !cancelling) return `${m.run_bar_queued()} · `;
		const { headline, count } = runView(progress, phases, { cancelling });
		return count ? m.run_tab_prefix({ phase: headline, ...count }) : `${headline} · `;
	}

	const FAVICON_TRACK = '#9AA3AD';
	const BUSY = '#168DD9';
	function icon(svg: string): string {
		return `data:image/svg+xml,${encodeURIComponent(
			`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">${svg}</svg>`
		)}`;
	}
	function ringIcon(fraction: number | null): string {
		// A quarter arc when there is no figure to show: running, amount unknown.
		const shown = fraction ?? 0.25;
		const length = 2 * Math.PI * 12;
		return icon(
			`<circle cx="16" cy="16" r="12" fill="none" stroke="${FAVICON_TRACK}" stroke-opacity=".45" stroke-width="6"/>` +
				`<circle cx="16" cy="16" r="12" fill="none" stroke="${BUSY}" stroke-width="6" stroke-linecap="round" ` +
				`stroke-dasharray="${(shown * length).toFixed(1)} ${length.toFixed(1)}" transform="rotate(-90 16 16)"/>`
		);
	}
	function endIcon(ok: boolean): string {
		return ok
			? icon(
					'<circle cx="16" cy="16" r="15" fill="#259F56"/><path d="M9 16.5l4.5 4.5L23 11" fill="none" stroke="#fff" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"/>'
				)
			: icon(
					'<circle cx="16" cy="16" r="15" fill="#D1262B"/><path d="M16 8v10M16 23v.5" stroke="#fff" stroke-width="3.5" stroke-linecap="round"/>'
				);
	}

	let originalIcon: string | null = null;
	$effect(() => {
		const progress = workflowActivity.progress;
		const ended = unseen;
		const link = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
		if (link) {
			originalIcon ??= link.href;
			link.href = progress ? ringIcon(progress.fraction) : ended ? endIcon(ended.ok) : originalIcon;
		}
		prefixTitle(progress ? runPrefix(progress) : ended ? (ended.ok ? '✓ ' : '✕ ') : '');
	});

	function took(state: WorkflowState): string {
		const own = (state.phases ?? []).filter((phase) => phase.in_run);
		const start = own
			.map((phase) => phase.started_at ?? '')
			.filter(Boolean)
			.sort()[0];
		const end = own
			.map((phase) => phase.completed_at ?? '')
			.filter(Boolean)
			.sort()
			.at(-1);
		return (start && end && formatElapsed(start, Date.parse(end))) || '';
	}

	function tell(ended: Ended, away: boolean): void {
		// While no run is open here (none yet, or another project's address), the
		// Analysis page opens it.
		const onClick = () =>
			currentRun.current
				? currentRun.open()
				: void goto(`${projectSectionHref(projectStore.id, 'analysis')}?panel=workflow`);
		if (ended.partial)
			toast.warning(m.run_bar_partial(), {
				action: { label: m.run_details_title(), onClick }
			});
		else if (ended.ok)
			toast.success(away ? m.run_away_ready({ time: ended.took }) : m.run_toast_complete(), {
				action: { label: m.run_details_title(), onClick }
			});
		else
			toast.error(away ? m.run_away_stopped() : m.run_stopped(), {
				action: { label: m.run_see_why(), onClick }
			});
	}

	// The end of a run this tab watched. Seen as it happened, the open run
	// panel says so itself; else a toast does. Unseen, the tab title and
	// icon keep it, a notification raises it if asked for, and a toast tells it
	// on return. A cancelled run was someone's choice: nothing to tell.
	let watched: string | null = null;
	$effect(() => {
		const state = workflowActivity.state;
		if (!state) return;
		if (workflowActivity.running) {
			watched = state.workflow_run_id;
			return;
		}
		if (watched !== state.workflow_run_id) return;
		watched = null;
		if (state.status === 'cancelled') return;
		const ok = state.status === 'succeeded';
		const partial = ok && (state.phases ?? []).some((phase) => phase.in_run && phase.warning_count);
		const ended = { ok, partial, took: took(state) };
		if (!document.hidden) {
			if (!currentRun.panelOpen) tell(ended, false);
			return;
		}
		unseen = ended;
		const project = projectStore.config?.name ?? '';
		if (ended.ok)
			runNotify.show(
				m.run_notify_ready_title({ project }),
				ended.partial ? m.run_bar_partial() : m.run_notify_ready_body({ time: ended.took })
			);
		else runNotify.show(m.run_notify_stopped_title({ project }), m.run_notify_stopped_body());
	});

	function onvisibilitychange(): void {
		if (document.hidden || !unseen) return;
		tell(unseen, true);
		unseen = null;
	}
</script>

<svelte:document {onvisibilitychange} />
