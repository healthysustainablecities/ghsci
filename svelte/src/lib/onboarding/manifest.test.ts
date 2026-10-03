import { describe, expect, it } from 'vitest';
import { ONBOARDING_STEPS, stepDone, stepHref } from './manifest';
import { getProjectReadiness } from '#lib/settings/readiness.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';

const readiness = getProjectReadiness(defaultProjectDraft());

describe('setup steps over readiness', () => {
	it('every step id is a real readiness section slug', () => {
		// The id IS the linkage. A step whose slug drifts renders as not-done
		// forever, linking to `/`, and nothing else would say so.
		const slugs = readiness.sections.map((s) => s.slug);
		for (const step of ONBOARDING_STEPS) expect(slugs).toContain(step.id);
	});

	it('an incomplete section is not done, and still links to itself', () => {
		// defaultProjectDraft has no region set.
		expect(stepDone(readiness, 'region')).toBe(false);
		expect(stepHref(readiness, 'region')).not.toBe('/');
	});

	it('an unknown id is not done and falls back to the root', () => {
		expect(stepDone(readiness, 'nope')).toBe(false);
		expect(stepHref(readiness, 'nope')).toBe('/');
	});
});
