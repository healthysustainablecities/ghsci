// The walking distance a reader explores one access destination at: per project and
// destination in localStorage (never in the config), starting at the published
// threshold. Every figure is the access view's, and carries the distance it was
// read at: only the latest distance's answer is kept, so a late response for an
// older distance never overwrites a newer one.
import { fetchAccessView, type AccessView } from '#lib/api/access.js';
import { latestOnly } from './accessView.js';

const STEP_M = 50;
export const MIN_THRESHOLD_M = 100;

type Group = AccessView['groups'][number];

/** The views at one distance: the city's, and every area file's groups. */
export type AccessAnswer = { threshold: number; view: AccessView; areaGroups: Group[] | null };

const storageKey = (projectId: string, key: string) => `ghsci:access-threshold:${projectId}:${key}`;

/** A stored distance on the slider's grid, within the project's search limit. */
const clamp = (value: number, horizon: number) =>
	Math.max(MIN_THRESHOLD_M, Math.floor(Math.min(value, horizon) / STEP_M) * STEP_M);

/** `areas`: also read the custom areas of every area file at each distance. */
export function accessThreshold(projectId: string, key: string, areas = false) {
	const storage = storageKey(projectId, key);
	const stored = Number(localStorage.getItem(storage)) || null;
	let value = $state<number | null>(null);
	let answer = $state<AccessAnswer | null>(null);
	let failed = $state(false);

	// `null`: the published threshold, which also says where the slider starts.
	const read = async (threshold: number | null, signal: AbortSignal) => {
		const query = threshold === null ? {} : { threshold_m: threshold };
		const region = await fetchAccessView(projectId, key, query, signal);
		const files = areas ? (region?.area_files ?? []) : [];
		const areaViews = await Promise.all(
			files.map((file) =>
				fetchAccessView(projectId, key, { ...query, unit: `area:${file.source_id}` }, signal)
			)
		);
		const areaGroups = files.length ? areaViews.flatMap((view) => view?.groups ?? []) : null;
		return { threshold, region, areaGroups };
	};
	const loader = latestOnly(
		read,
		(result) => {
			if (!('ok' in result)) {
				// Back to the distance the figures on screen were read at.
				failed = true;
				if (answer) {
					value = answer.threshold;
					localStorage.setItem(storage, String(answer.threshold));
				}
				return;
			}
			failed = false;
			const { region, areaGroups } = result.ok;
			if (!region) return; // not computed yet: the published map stays
			let threshold = result.ok.threshold;
			if (threshold === null) {
				threshold = region.published.threshold_m;
				// The published threshold exactly; only a stored one is snapped.
				const start = stored === null ? threshold : clamp(stored, region.horizon_m);
				value = start;
				if (start !== threshold) {
					loader.request(start);
					return;
				}
			}
			answer = { threshold, view: region, areaGroups };
		},
		// The control debounces a drag itself.
		0
	);
	loader.request(null);

	return {
		/** The distance the control holds. */
		get value() {
			return value;
		},
		/** The latest answer, with the distance it was read at; it lags `value`
		 *  while a read is on its way. */
		get answer() {
			return answer;
		},
		/** `answer` when it is for `value`, else null (still reading). */
		get current() {
			return answer && answer.threshold === value ? answer : null;
		},
		/** The last read failed; `value` went back to the answered distance. */
		get failed() {
			return failed;
		},
		set(next: number) {
			value = next;
			localStorage.setItem(storage, String(next));
			loader.request(next);
		},
		/** Read the current distance again (its raster was pruned). */
		refresh() {
			if (value !== null) loader.request(value);
		},
		dispose: loader.dispose
	};
}

export type AccessThreshold = ReturnType<typeof accessThreshold>;
