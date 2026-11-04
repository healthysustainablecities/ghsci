import { describe, it, expect } from 'vitest';
import { buildSectionUiSchema } from './uiSchema';

type WithObjectField = { 'ui:components'?: { objectField?: unknown } };
type Ui = Record<string, WithObjectField>;

describe('buildSectionUiSchema', () => {
	const full = {
		properties: {
			open_space: { $ref: '#/$defs/OpenSpaceConfig' },
			country: { anyOf: [{ $ref: '#/$defs/CountryReference' }, { type: 'null' }] },
			metric_crs: { anyOf: [{ $ref: '#/$defs/CRSReference' }, { type: 'null' }] }
		},
		$defs: {
			OpenSpaceConfig: {
				type: 'object',
				properties: {
					threshold: { $ref: '#/$defs/Threshold' },
					origin_pop_threshold: { anyOf: [{ $ref: '#/$defs/Threshold' }, { type: 'null' }] },
					name: { type: 'string' },
					method: { enum: ['a', 'b'], 'x-ui': { advanced: true, enumNames: ['First', 'Second'] } }
				}
			},
			Threshold: { type: 'object' },
			CountryReference: { type: 'object' },
			CRSReference: { type: 'object' }
		}
	};

	it('routes a section that IS a widget-backed ref to that widget at the root', () => {
		expect(
			(buildSectionUiSchema(full, 'country') as WithObjectField)['ui:components']?.objectField
		).toBeTruthy();
		expect(
			(buildSectionUiSchema(full, 'metric_crs') as WithObjectField)['ui:components']?.objectField
		).toBeTruthy();
	});

	it('routes Threshold-typed props (direct and Optional) to the ThresholdField widget', () => {
		const ui = buildSectionUiSchema(full, 'open_space') as Ui;
		expect(ui.threshold?.['ui:components']?.objectField).toBeTruthy();
		expect(ui.origin_pop_threshold?.['ui:components']?.objectField).toBeTruthy();
	});

	it("names a field's options from its x-ui.enumNames", () => {
		const ui = buildSectionUiSchema(full, 'open_space') as Record<string, unknown>;
		expect(ui.method).toEqual({
			'ui:components': { stringField: 'enumField' },
			'ui:options': { enumNames: ['First', 'Second'] }
		});
	});

	it('leaves plain fields untouched and unknown sections empty', () => {
		const ui = buildSectionUiSchema(full, 'open_space') as Ui;
		expect(ui.name).toBeUndefined();
		expect(buildSectionUiSchema(full, 'nope')).toEqual({});
	});
});
