import { describe, expect, it } from 'vitest';
import * as m from '#lib/paraglide/messages.js';
import { projectionRefusal } from './projectionRefusal';

const context = {
	distance_error: 0.036,
	limit: 0.005,
	accepted_limit: 0.04,
	suggested_crs: 'EPSG:32628'
};
const measured =
	'This projection gets distances on this study area wrong by up to 3.6% (limit 0.5%).';
const zone = 'Use EPSG:32628, or leave the field empty for the automatic one.';
const allow = 'If you need this projection, turn on the setting below.';

describe('projectionRefusal', () => {
	it('gives the figures, the zone and the exception', () => {
		expect(projectionRefusal(context)).toBe(`${measured} ${zone} ${allow}`);
	});

	it('offers no exception for an error it would not admit', () => {
		expect(projectionRefusal({ ...context, distance_error: 0.05 })).not.toContain(allow);
	});

	it('offers no exception that is already on', () => {
		expect(projectionRefusal({ ...context, limit: 0.04 })).not.toContain(allow);
	});

	it('says the general sentence when nothing was measured', () => {
		expect(projectionRefusal(undefined)).toBe(m.run_failure_projection_message());
	});
});
