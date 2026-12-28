import { SvelteMap } from 'svelte/reactivity';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import { canonicalGrid, gridFilters } from '#lib/stores/project/defaults.js';
import { defaultAt, type JsonSchema } from './schema.js';
import { settingOf, type SettingId } from './registry.js';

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

/** What a setting is when nobody chose: the project's grid decides which points are left
 *  out, the server's model everything else. */
function storedDefault(path: string, config: ProjectDraftConfig, schema: JsonSchema): unknown {
	const grid = config.aggregation?.method ?? canonicalGrid().method!;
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

export function valueOf(id: SettingId, config: ProjectDraftConfig, schema: JsonSchema): unknown {
	const { path, stored: as } = settingOf(id);
	const value = stored(config, path);
	if (value === undefined) return defaultOf(id, config, schema);
	return as ? as.read(value) : value;
}

/** Nothing said, in any of the ways a draft says it. */
const isEmpty = (value: unknown): boolean =>
	value == null ||
	value === '' ||
	(typeof value === 'object' && Object.values(value).every(isEmpty));

/** The same value: a key left out is the same as an empty one. */
function same(a: unknown, b: unknown): boolean {
	if (isEmpty(a) || isEmpty(b)) return isEmpty(a) && isEmpty(b);
	if (typeof a !== 'object' || typeof b !== 'object') return a === b;
	const [left, right] = [a as Node, b as Node];
	return [...new Set([...Object.keys(left), ...Object.keys(right)])].every((key) =>
		same(left[key], right[key])
	);
}

export const isChanged = (id: SettingId, config: ProjectDraftConfig, schema: JsonSchema): boolean =>
	!same(valueOf(id, config, schema), defaultOf(id, config, schema));

export function setValue(id: SettingId, config: ProjectDraftConfig, value: unknown): void {
	const { path, stored: as } = settingOf(id);
	store(config, path, as ? as.write(value) : value);
}

export function resetValue(id: SettingId, config: ProjectDraftConfig, schema: JsonSchema): void {
	const { path } = settingOf(id);
	store(config, path, storedDefault(path, config, schema));
	problems.delete(id);
}

/** Why what is typed in a setting was not saved. */
export const problems = new SvelteMap<SettingId, string>();
