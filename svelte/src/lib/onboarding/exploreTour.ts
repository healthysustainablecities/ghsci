// Optional, replayable tour of the Explore map — the one screen dense enough to
// justify element-highlighting (research shows forced tours underperform, so
// this is never auto-fired; the Help menu launches it).
//
// R3 (MapLibre): controls mount after the map loads and some UI only exists in
// the DOM when open. So we target stable `data-tour="…"` anchors on always-
// present wrappers, start only once those anchors exist, and skip any step whose
// element is missing rather than crashing the tour.

import { driver, type DriveStep } from 'driver.js';
import 'driver.js/dist/driver.css';

const STEPS: DriveStep[] = [
	{
		element: '[data-tour="explore-map"]',
		popover: {
			title: 'The map',
			description: 'Your study region and its data layers render here. Pan and zoom like any map.'
		}
	},
	{
		element: '[data-tour="explore-layers"]',
		popover: {
			title: 'Layers',
			description: 'Toggle population, network, destinations, and open space on and off.'
		}
	},
	{
		element: '[data-tour="explore-build"]',
		popover: {
			title: 'Build & refresh',
			description: 'Ingest the latest data for the region, or pull fresh sources.'
		}
	}
];

/** Keep only steps whose target is actually in the DOM (R3) — a missing anchor
 *  would otherwise abort the whole tour. A bare-string element is always kept. */
function presentSteps(): DriveStep[] {
	return STEPS.filter((s) => {
		if (typeof s.element !== 'string') return true;
		return document.querySelector(s.element) != null;
	});
}

/** Launch the Explore tour. Returns false (and does nothing) if the page isn't
 *  ready yet — the caller can surface a hint. */
export function startExploreTour(): boolean {
	const steps = presentSteps();
	if (steps.length === 0) return false;

	const reduceMotion =
		typeof window !== 'undefined' &&
		window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;

	const d = driver({ showProgress: true, animate: !reduceMotion, steps });
	d.drive();
	return true;
}
