import { SvelteMap } from 'svelte/reactivity';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import {
	applyGrid,
	canonicalGrid,
	gridFilters,
	gridMethodology,
	NEW_PROJECT_GRID
} from '#lib/stores/project/defaults.js';
import { populationIsUpload } from '#lib/stores/project/population.js';
import { DAY_KEYS, type AggregationCfg } from '#lib/stores/project/types.js';
import { defaultAt, type JsonSchema } from './schema.js';
import { settingIds, settingOf, type SettingId } from './registry.js';

// A setting's value in the draft, by its place in the registry.

type Node = Record<string, unknown>;

function stored(config: ProjectDraftConfig, path: string): unknown {
	return path
		.split('.')
		.reduce<unknown>((node, key) => (node as Node | null | undefined)?.[key], config);
}

function store(config: ProjectDraftConfig, path: string, value: unknown): void {
	const keys = path.split('.');
	const last = keys.pop()!;
	let node = config as unknown as Node;
	// Read back through the draft: only what it holds is watched.
	for (const key of keys) {
		node[key] ??= {};
		node = node[key] as Node;
	}
	if (value === undefined) delete node[last];
	else node[last] = value;
}

/** What a setting is when nobody chose: the project's grid decides which method and points are
 *  used, a population file which grid it stays on, the server's model everything else. */
function storedDefault(path: string, config: ProjectDraftConfig, schema: JsonSchema): unknown {
	const grid = config.aggregation?.method ?? canonicalGrid().method!;
	if (path === 'aggregation')
		return populationIsUpload(config.sources.population)
			? (config.aggregation ?? canonicalGrid())
			: { method: NEW_PROJECT_GRID };
	// No timetable says its own.
	if (path === 'sources.gtfs') return undefined;
	if (path === 'methodology') return gridMethodology(grid);
	// The model does not list a source's own parameters.
	if (path === 'sources.osm.params.osm_extract_source') return 'Geofabrik';
	const byGrid: Node = Object.fromEntries(
		Object.entries(gridFilters(grid)).map(([key, value]) => [`sample_points.${key}`, value])
	);
	return path in byGrid ? byGrid[path] : defaultAt(schema, path);
}

export function defaultOf(id: SettingId, config: ProjectDraftConfig, schema: JsonSchema): unknown {
	const { path, stored: as } = settingOf(id);
	const value = storedDefault(path, config, schema);
	return as ? as.read(value) : value;
}

/** What a run uses for a setting the project file leaves out: the server's own default grid,
 *  which is not a new project's, and what goes with it. */
const leftOut = (path: string, config: ProjectDraftConfig, schema: JsonSchema): unknown =>
	path === 'aggregation'
		? canonicalGrid()
		: storedDefault(path, { ...config, aggregation: canonicalGrid() }, schema);

export function valueOf(id: SettingId, config: ProjectDraftConfig, schema: JsonSchema): unknown {
	const { path, stored: as } = settingOf(id);
	let value = stored(config, path);
	if (value === undefined) value = leftOut(path, config, schema);
	return as ? as.read(value) : value;
}

/** Nothing said, in any of the ways a draft says it. */
const isEmpty = (value: unknown): boolean =>
	value == null ||
	value === '' ||
	(typeof value === 'object' && Object.values(value).every(isEmpty));

/** The same value: a key left out is the same as an empty one. */
export function same(a: unknown, b: unknown): boolean {
	if (isEmpty(a) || isEmpty(b)) return isEmpty(a) && isEmpty(b);
	if (typeof a !== 'object' || typeof b !== 'object') return a === b;
	const [left, right] = [a as Node, b as Node];
	return Object.keys({ ...left, ...right }).every((key) => same(left[key], right[key]));
}

/** Away from its default, which what the study is about does not have. */
export const isChanged = (id: SettingId, config: ProjectDraftConfig, schema: JsonSchema): boolean =>
	!settingOf(id).given && !same(valueOf(id, config, schema), defaultOf(id, config, schema));

export function setValue(id: SettingId, config: ProjectDraftConfig, value: unknown): void {
	const { path, stored: as } = settingOf(id);
	store(config, path, as?.write ? as.write(value) : value);
}

export function resetValue(id: SettingId, config: ProjectDraftConfig, schema: JsonSchema): void {
	const { path } = settingOf(id);
	problems.delete(id);
	const back = storedDefault(path, config, schema);
	if (path === 'aggregation') applyGrid(config, (back as AggregationCfg).method!);
	else if (path === 'sources.gtfs')
		for (const { params } of config.sources.gtfs ?? [])
			for (const key of DAY_KEYS) delete params[key];
	else store(config, path, back);
}

/** Every setting that is not at its default. */
export const changedSettings = (config: ProjectDraftConfig, schema: JsonSchema): SettingId[] =>
	settingIds.filter((id) => isChanged(id, config, schema));

/** Everything that has a default back to it. The grid first: others follow from it. */
export function restoreDefaults(config: ProjectDraftConfig, schema: JsonSchema): void {
	if (isChanged('grid', config, schema)) resetValue('grid', config, schema);
	for (const id of changedSettings(config, schema)) resetValue(id, config, schema);
	problems.clear();
}

/** Why what is typed in a setting, or in the project file, was not saved. */
export const problems = new SvelteMap<SettingId | 'file', string>();
