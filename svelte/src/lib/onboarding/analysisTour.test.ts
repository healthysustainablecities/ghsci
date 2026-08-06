// Node-project test (`.test.ts`, not `.svelte.test.ts` — the suffix picks the
// runner). Everything here is about the STEP LISTS, which are pure data; the
// walkthrough against real DOM and real CSS is the e2e in
// `tests/e2e/analysis-workspace.spec.ts`.
import { describe, expect, it } from 'vitest';
import { stepsFor } from './analysisTour';
import { TOUR_ANCHORS } from './tourAnchors';

const ANCHOR_NAMES: string[] = Object.values(TOUR_ANCHORS);

describe('analysis tour steps', () => {
	it('has a story for a project with results and a different one without', () => {
		const reading = stepsFor(true);
		const gettingThere = stepsFor(false);

		expect(reading.length).toBeGreaterThan(0);
		expect(gettingThere.length).toBeGreaterThan(0);
		// R1: the empty-project tour is its OWN list, not the results tour with
		// holes in it. If these ever coincide, the state branch has collapsed.
		expect(reading.map((s) => s.at)).not.toEqual(gettingThere.map((s) => s.at));
	});

	it.each([
		['with results', true],
		['without results', false]
	])('every step %s targets a declared anchor and says something', (_label, hasResults) => {
		const steps = stepsFor(hasResults);
		for (const step of steps) {
			// No hand-written selector can creep back in: the only legal targets
			// are the names components actually render.
			expect(ANCHOR_NAMES).toContain(step.at);
			expect(step.title.trim()).not.toBe('');
			expect(step.body.trim()).not.toBe('');
		}
	});

	it.each([
		['with results', true],
		['without results', false]
	])('does not highlight the same anchor twice %s', (_label, hasResults) => {
		const at = stepsFor(hasResults).map((s) => s.at);
		expect(new Set(at).size).toBe(at.length);
	});

	// The reveal ids are NOT checked against `lib/analysis/panels.ts` here: that
	// registry imports the panel components, and pulling .svelte files into the
	// node runner hangs the import. The e2e asserts it where it is actually
	// observable — the tabpanel's label at the Input layers step.
});
