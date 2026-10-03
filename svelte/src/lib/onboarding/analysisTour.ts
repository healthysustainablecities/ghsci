// The Analysis workspace tour.
//
// Never auto-fires. Forced tours underperform; this one is launched from the
// Help menu and is replayable forever (see `HelpMenu.svelte`).
//
// Two things this file is deliberate about, because the previous version got
// both wrong and nothing noticed for a day:
//
// R1 — THE STEP LIST IS BUILT FROM STATE, NOT FILTERED AFTERWARDS. The old
// version listed every step it could imagine and dropped the ones whose anchor
// was missing. When the run control moved into the workflow bar and took
// `data-tour="analysis-run"` with it, that filter turned a broken step into an
// invisible one: the tour silently became 2 steps and kept saying so. A tour of
// a project that has never run should not merely be the results tour with holes
// in it — it is a different story, so it is a different list.
//
// R2 — READINESS IS READ FROM THE DOM. `HelpMenu` lives in the top bar and has
// no access to the page's queries, and threading that state up would couple a
// global menu to one route's internals. The legend renders only inside
// `{#if frame}` — metric, values and geometry all settled — so its presence in
// the DOM IS "this project has readable results". A tour points at the DOM;
// asking the DOM is not a shortcut, it is the correct question.
//
// driver.js and its CSS are imported dynamically so a feature opened once per
// user does not sit in the root layout chunk (~8 KB gz) for everyone.

import type { Config, DriveStep } from 'driver.js';
import * as m from '#lib/paraglide/messages.js';
import { analysisPanels } from '#lib/stores/analysisPanels.svelte.js';
import { onboardingStore } from '#lib/stores/onboarding.svelte.js';
import { TOUR_ANCHORS, TOUR_RESULTS_ATTR, anchor, type TourAnchor } from './tourAnchors';

/** Panel ids from `lib/analysis/panels.ts`. Steps that need a panel open name it
 *  here; the rail is driven to that tool before the step highlights. */
const CITY_SUMMARY_PANEL = 'city-summary';
const LAYERS_PANEL = 'layers';

type StepSpec = {
	at: TourAnchor;
	title: string;
	body: string;
	/** Expand the rail on this tool before highlighting. */
	reveal?: string;
};

/** `reveal()` is a rune write, so the panel lands a microtask later and driver
 *  would otherwise measure an element that does not exist yet. */
const PANEL_RENDER_MS = 300;

function toDriveStep({ at, title, body, reveal }: StepSpec): DriveStep {
	const wait = reveal ? PANEL_RENDER_MS : 0;
	return {
		element: anchor(at),
		popover: { title, description: body },
		...(reveal ? { onHighlightStarted: () => analysisPanels.reveal(reveal) } : {}),
		...(wait ? { waitForElement: wait } : {})
	};
}

/** The project has results on screen: how to read them. */
function readingSteps(): StepSpec[] {
	return [
		// The legend is described here rather than highlighted on its own: it only
		// enters the DOM once the first values have finished PAINTING, so a step of
		// its own was skipped whenever the tour was opened during that load — and a
		// tour that says "of 6" and shows 5 is the silent-drift defect this file
		// exists to have removed. It sits inside the map anchor, so it is already
		// lit up by this step.
		{ at: TOUR_ANCHORS.map, title: m.tour_map_title(), body: m.tour_map_body() },
		{
			at: TOUR_ANCHORS.indicator,
			title: m.tour_indicator_title(),
			body: m.tour_indicator_body(),
			// The picker sits above every tool, so any open one will do; the city
			// summary is the default tool, so it is the one a reader already knows.
			reveal: CITY_SUMMARY_PANEL
		},
		{
			at: TOUR_ANCHORS.panel,
			title: m.tour_layers_title(),
			body: m.tour_layers_body(),
			reveal: LAYERS_PANEL
		},
		{ at: TOUR_ANCHORS.workflow, title: m.tour_workflow_title(), body: m.tour_workflow_body() }
	];
}

/** Nothing has been computed yet: what has to happen before there is a map. */
function gettingThereSteps(): StepSpec[] {
	return [
		{ at: TOUR_ANCHORS.workflow, title: m.tour_phases_title(), body: m.tour_phases_body() },
		{ at: TOUR_ANCHORS.run, title: m.tour_run_title(), body: m.tour_run_body() },
		{ at: TOUR_ANCHORS.rail, title: m.tour_pending_title(), body: m.tour_pending_body() }
	];
}

/** R2. Exported so the unit test can drive both branches without a browser. */
export function stepsFor(hasResults: boolean): StepSpec[] {
	return hasResults ? readingSteps() : gettingThereSteps();
}

/** Whether this project has readable results (R2) — declared by the page, which
 *  knows as soon as the indicator catalog settles, rather than inferred from the
 *  legend, which only exists once the first values have finished painting. */
function hasResults(): boolean {
	return document.querySelector(`[${TOUR_RESULTS_ATTR}="true"]`) != null;
}

/** The live tour, if one is running. Module-level so a second launch replaces
 *  the first rather than stacking two overlays. */
let active: { destroy: () => void } | null = null;

/**
 * Launch the Analysis tour.
 *
 * Returns a `stop` function on success, or `null` when the page is not ready
 * (queries still in flight, so not one anchor is mounted) — the caller surfaces
 * a hint. The caller holds `stop` rather than importing a teardown function,
 * which is what keeps driver.js out of its chunk.
 */
export async function startAnalysisTour(): Promise<(() => void) | null> {
	// A second launch while one is running: drop the first.
	active?.destroy();
	active = null;

	const specs = stepsFor(hasResults());
	// Nothing mounted at all means the workspace has not rendered yet. Anything
	// less than that is a normal partial state and the tour handles it.
	if (!specs.some((s) => document.querySelector(anchor(s.at)))) return null;

	const [{ driver }] = await Promise.all([
		import('driver.js'),
		import('driver.js/dist/driver.css')
	]);
	await import('./tour.css');

	// Restore the workspace exactly as we found it: a tour must not silently
	// rearrange someone's panels on its way out.
	const railBefore = analysisPanels.railOpen;
	const panelBefore = analysisPanels.activePanelId;

	const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;

	let finished = false;

	/** Hand the workspace back. Idempotent, because it is reachable from driver's
	 *  own close paths AND from the `stop` the caller holds. */
	function finish(): void {
		if (finished) return;
		finished = true;
		active = null;
		analysisPanels.setRailOpen(railBefore);
		analysisPanels.setActivePanel(panelBefore);
		onboardingStore.analysisTourSeen = true;
	}

	const config: Config = {
		steps: specs.map(toDriveStep),
		popoverClass: 'ghsci-tour',
		showProgress: true,
		progressText: m.tour_progress({ current: '{{current}}', total: '{{total}}' }),
		nextBtnText: m.tour_next(),
		prevBtnText: m.tour_prev(),
		doneBtnText: m.tour_done(),
		// The highlighted element stays clickable by default, which on the run
		// step means a stray click starts a real multi-minute analysis from
		// inside a tour about not starting one.
		disableActiveInteraction: true,
		smoothScroll: true,
		// Belt and braces for R1: state picks the list, but an anchor can still
		// disappear mid-tour (a run starting swaps the run control for Cancel).
		skipMissingElement: true,
		// app.css already zeroes transitions under prefers-reduced-motion, but
		// driver's animated path waits on `transitionend` — which a zeroed
		// duration can leave unfired. Skip the animation rather than the event.
		animate: !reduceMotion,
		onPopoverRender: (popover) => {
			// driver sets role="dialog" + labelledby/describedby and traps Tab, but
			// not aria-modal, without which SRs may still offer the page behind it.
			popover.wrapper.setAttribute('aria-modal', 'true');
		},
		// NOT `onDestroyed`, which looks like the obvious hook and is not one: in
		// driver 1.8 it fires only `if (__activeElement && __activeStep)` — internal
		// state that is populated during a highlight TRANSITION. Close the tour the
		// ordinary way, from a step that is sitting still, and it never runs. Both
		// the panel restore below and the seen flag were silently skipped.
		//
		// `onDestroyStarted` always fires. It is driver's confirm gate, so it also
		// CANCELS the teardown — calling `destroy()` from inside re-enters with the
		// gate bypassed, which is the library's own documented pattern for this.
		onDestroyStarted: (_element, _step, { driver: d }) => {
			finish();
			d.destroy();
		}
	};

	const d = driver(config);
	active = d;
	d.drive();

	// The caller's teardown (a route change) goes through `destroy()` directly,
	// which bypasses the gate above — so it restores here rather than relying on
	// a hook it has deliberately skipped.
	return () => {
		finish();
		d.destroy();
	};
}
