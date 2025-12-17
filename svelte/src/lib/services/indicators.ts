import { api } from '$lib/api/client';
import type { components } from '$lib/types/api';

type IndicatorSchema = components['schemas']['IndicatorSchema'];

/**
 * Get the full schema for a specific indicator including all detailed fields.
 *
 * Returns complete metadata: input_layers, parameters, output_type, output_format.
 * Uses the same schema format as listIndicators(), just for a single indicator.
 *
 * @param indicatorId - The unique identifier of the indicator
 * @returns Promise with data and error fields
 */
export async function getIndicatorSchema(
	indicatorId: string
): Promise<{ data: IndicatorSchema | null; error: string | null }> {
	try {
		const res = await api.GET('/api/v1/indicators/{indicator_id}/schema', {
			params: {
				path: {
					indicator_id: indicatorId
				}
			}
		});
		return { data: res.data ?? null, error: (res as any).error?.message ?? null };
	} catch (e) {
		return { data: null, error: e instanceof Error ? e.message : 'Failed to get indicator schema' };
	}
}

/**
 * List all available indicators.
 * Returns complete indicator schemas with all fields (input_layers, parameters,
 * output_type, output_format). Uses the same schema format as getIndicatorSchema(),
 * just for all indicators.
 *
 * @returns Promise with data and error fields
 */
export async function listIndicators(): Promise<{
	data: IndicatorSchema[] | null;
	error: string | null;
}> {
	try {
		const res = await api.GET('/api/v1/indicators');
		return { data: res.data ?? null, error: (res as any).error?.message ?? null };
	} catch (e) {
		return { data: null, error: e instanceof Error ? e.message : 'Failed to list indicators' };
	}
}
