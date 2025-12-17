export { default as ParameterForm } from './ParameterForm.svelte';
export { default as IndicatorList } from './IndicatorList.svelte';

// Re-export types for convenience
import type { components } from '$lib/types/api';
import type { ParameterFormProps } from './ParameterForm.svelte';

export type IndicatorSchema = components['schemas']['IndicatorSchema'];
export type ParameterSchema = components['schemas']['ParameterSchema'];
export type LayerSpec = components['schemas']['LayerSpec'];
export type { ParameterFormProps };
