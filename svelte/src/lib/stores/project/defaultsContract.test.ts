import { describe, expect, it } from 'vitest';

import schema from '../../../../../tests/fixtures/project_config_schema_baseline.json';

import {
	DEFAULT_CANONICAL_GRID,
	DEFAULT_FISHNET_SIZE_M,
	DEFAULT_METHODOLOGY,
	DEFAULT_REGION_BUFFER_M,
	defaultProjectDraft,
	defaultStreetNetwork,
	gridFilters
} from './defaults';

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
type SchemaShape = {
	properties: Record<string, { default?: unknown }>;
	$defs: Record<
		string,
		{
			description?: string;
			properties: Record<string, { default?: unknown; deprecated?: boolean; description?: string }>;
		}
	>;
};
const typedSchema = schema as unknown as SchemaShape;
const defs = typedSchema.$defs;

describe('the seeded sample-point defaults match the backend schema', () => {
	const backend = defs.SamplePointsConfig.properties;
	const seeded = defaultProjectDraft().sample_points as unknown as Record<string, unknown>;

	for (const field of Object.keys(seeded)) {
		it(`${field}`, () => {
			expect(backend[field], `${field} is not a SamplePointsConfig field`).toBeDefined();
			expect(backend[field].deprecated, `${field} is deprecated and must not be seeded`).not.toBe(
				true
			);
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

describe('the seeded street-network defaults match the backend schema', () => {
	const backend = defs.StreetNetworkConfig.properties;
	const seeded = defaultStreetNetwork() as unknown as Record<string, unknown>;

	for (const field of Object.keys(seeded)) {
		it(`${field}`, () => {
			expect(backend[field], `${field} is not a StreetNetworkConfig field`).toBeDefined();
			expect(seeded[field]).toEqual(backend[field].default);
		});
	}
});

describe('the seeded aggregation and methodology defaults match the backend schema', () => {
	it('DEFAULT_METHODOLOGY matches backend ProjectConfig.methodology default', () => {
		expect(DEFAULT_METHODOLOGY).toBe(typedSchema.properties.methodology.default);
	});

	it('DEFAULT_REGION_BUFFER_M matches backend RegionFromPlace.buffer_m default', () => {
		expect(DEFAULT_REGION_BUFFER_M).toBe(defs.RegionFromPlace.properties.buffer_m.default);
	});

	it('seeded poi defaults match backend PoiConfig defaults', () => {
		const backend = defs.PoiConfig.properties;
		const seeded = defaultProjectDraft().poi as unknown as Record<string, unknown>;
		for (const field of Object.keys(seeded)) {
			expect(backend[field], `${field} is not a PoiConfig field`).toBeDefined();
			expect(seeded[field]).toEqual(backend[field].default);
		}
	});

	it('CanonicalGridAggregation default grid matches backend', () => {
		const backend = defs.CanonicalGridAggregation.properties;
		expect(DEFAULT_CANONICAL_GRID).toBe(backend.active_grid_name.default);
	});

	it('RegularGridAggregation default cell size matches backend', () => {
		const backend = defs.RegularGridAggregation.properties;
		expect(DEFAULT_FISHNET_SIZE_M).toBe(backend.grid_size_m.default);
	});

	it('PopulationConfig and Threshold expose descriptions in JSON Schema', () => {
		expect(defs.PopulationConfig.properties.round_value).toHaveProperty('description');
		expect(defs.PopulationConfig.properties.threshold).toHaveProperty('description');
		expect(defs.Threshold).toHaveProperty('description');
	});
});
