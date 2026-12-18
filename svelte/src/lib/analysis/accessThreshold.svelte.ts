// The walking distance a reader explores one access destination at: per project and
// destination in localStorage (never in the config), starting at the published
// threshold. Every figure is the access view's; only the latest distance's answer
// is kept, so a late response for an older distance never overwrites a newer one.
import { fetchAccessView, type AccessView } from '#lib/api/access.js';
import { latestOnly } from './accessView.js';

const STEP_M = 50;
export const MIN_THRESHOLD_M = 100;

const storageKey = (projectId: string, key: string) => `ghsci:access-threshold:${projectId}:${key}`;

/** A stored distance on the slider's grid, within the project's search limit. */
const clamp = (value: number, horizon: number) =>
	Math.max(MIN_THRESHOLD_M, Math.floor(Math.min(value, horizon) / STEP_M) * STEP_M);

/** `areas`: also read the custom areas of the project's area file at each distance. */
export function accessThreshold(projectId: string, key: string, areas = false) {
	const stored = Number(localStorage.getItem(storageKey(projectId, key))) || null;
	let value = $state<number | null>(null);
	let view = $state<AccessView | null>(null);
	let areaView = $state<AccessView | null>(null);

	// `null`: the published threshold, which also says where the slider starts.
	const read = async (threshold: number | null, signal: AbortSignal) => {
		const query = threshold === null ? {} : { threshold_m: threshold };
		const region = await fetchAccessView(projectId, key, query, signal);
		const file = areas ? region?.area_files[0] : undefined;
		const area = file
			? await fetchAccessView(projectId, key, { ...query, unit: `area:${file.source_id}` }, signal)
			: null;
		return { threshold, region, area };
	};
	const loader = latestOnly(
		read,
		(result) => {
			if (!('ok' in result)) return;
			const { threshold, region, area } = result.ok;
			if (region && threshold === null) {
				const start = clamp(stored ?? region.published.threshold_m, region.horizon_m);
				value = start;
				if (start !== region.published.threshold_m) {
					loader.request(start);
					return;
				}
			}
			view = region;
			areaView = area;
		},
		// The control debounces a drag itself.
		0
	);
	loader.request(null);

	return {
		get value() {
			return value;
		},
		/** The latest distance's view; null until it answers, or before a run computed it. */
		get view() {
			return view;
		},
		/** The areas at the same distance; null without `areas` or an area file. */
		get areaView() {
			return areaView;
		},
		set(next: number) {
			value = next;
			localStorage.setItem(storageKey(projectId, key), String(next));
			loader.request(next);
		},
		dispose: loader.dispose
	};
}

export type AccessThreshold = ReturnType<typeof accessThreshold>;
