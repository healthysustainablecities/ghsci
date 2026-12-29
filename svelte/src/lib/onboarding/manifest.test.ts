import { expect, it } from 'vitest';
import { needs } from '#lib/settings/readiness.js';
import { defaultProjectDraft } from '#lib/stores/project/defaults.js';
import { ONBOARDING_STEPS } from './manifest';

it('asks for all that a new project needs, each thing in one step', () => {
	const covered = ONBOARDING_STEPS.flatMap(({ covers }) => covers);
	const config = defaultProjectDraft();
	config.name = '';
	config.sources.population.params = {};
	config.sources.osm = null;
	for (const id of needs(config)) expect(covered).toContain(id);
	expect(new Set(covered).size).toBe(covered.length);
});
