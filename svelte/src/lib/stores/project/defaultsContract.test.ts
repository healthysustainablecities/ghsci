import { describe, expect, it } from 'vitest';

import schema from '../../../../../tests/fixtures/project_config_schema_baseline.json';

import { defaultProjectDraft, gridFilters } from './defaults';

/** The frontend seeds a new project's draft with concrete values so the editor
 *  binds to something, which means it carries a SECOND copy of defaults the
 *  backend already owns. Nothing used to hold the two together: when
 *  `origin_pop_threshold` moved to off, the frontend kept writing the old
 *  on-at-1-person value into every new project, so the change reached nobody
 *  who created a project through the UI. Two real cities were configured that
 *  way before it was noticed.
 *
 *  The committed JSON Schema baseline is the backend's own published contract,
 *  so comparing against it costs nothing and fails loudly on the next drift. */
describe('the seeded sample-point defaults match the backend schema', () => {
	const backend = (
		schema as unknown as {
			$defs: { SamplePointsConfig: { properties: Record<string, { default?: unknown }> } };
		}
	).$defs.SamplePointsConfig.properties;

	const seeded = defaultProjectDraft().sample_points as unknown as Record<string, unknown>;

	for (const field of Object.keys(seeded)) {
		it(`${field}`, () => {
			expect(backend[field], `${field} is not a SamplePointsConfig field`).toBeDefined();
			expect(seeded[field]).toEqual(backend[field].default);
		});
	}

	it('the Custom grid’s filters are the backend defaults', () => {
		for (const [field, value] of Object.entries(gridFilters('canonical')))
			expect(value, field).toEqual(backend[field].default);
	});

	it('the Standard grid’s filters are backend fields', () => {
		for (const field of Object.keys(gridFilters('legacy_grid')))
			expect(backend, field).toHaveProperty(field);
	});
});
