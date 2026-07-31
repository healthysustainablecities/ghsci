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
		element: '[data-tour="analysis-map"]',
		popover: {
			title: 'The map',
			description:
				'The selected indicator paints here, over your study region and its input layers.'
		}
	},
	{
		element: '[data-tour="analysis-rail"]',
		popover: {
			title: 'Indicators and layers',
			description:
				'Pick which indicator to read, and overlay the input layers it was computed from.'
		}
	},
	{
		element: '[data-tour="analysis-run"]',
		popover: {
			title: 'Run analysis',
			description:
				'One command builds the input layers and computes the indicators. Nothing runs until you ask.'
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
