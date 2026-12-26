import * as m from '#lib/paraglide/messages.js';
import { projectPath, projectRouteOf } from './paths';

type ProjectSectionId = 'overview' | 'analysis' | 'data' | 'settings';

type ProjectSection = {
	id: ProjectSectionId;
	label: () => string;
	/** Path relative to `/projects/{id}`. */
	path: string;
	/** Top-level route segment used for boundary-safe active matching. */
	match: string;
};

/** The four durable project intents: labels, paths and activity ownership. */
const projectSections = [
	{ id: 'overview', label: m.topbar_overview, path: '', match: '' },
	{
		id: 'analysis',
		label: m.topbar_analysis,
		path: 'analysis',
		match: 'analysis'
	},
	{ id: 'data', label: m.topbar_data, path: 'data', match: 'data' },
	{
		id: 'settings',
		label: m.topbar_settings,
		path: 'settings/general',
		match: 'settings'
	}
] as const satisfies readonly ProjectSection[];

/** The project's pages, in the top bar's order. Settings is the bar's gear. */
export const projectTabs = projectSections.filter(({ id }) => id !== 'settings');

function projectSection(id: ProjectSectionId): ProjectSection {
	return projectSections.find((section) => section.id === id)!;
}

export function projectSectionHref(projectId: string, id: ProjectSectionId): string {
	return projectPath(projectId, projectSection(id).path);
}

export function activeProjectSection(pathname: string, projectId: string): ProjectSectionId | null {
	const route = projectRouteOf(pathname);
	if (!projectId || route.projectId !== projectId) return null;
	const topLevel = route.section.split('/')[0] ?? '';
	return projectSections.find((section) => section.match === topLevel)?.id ?? null;
}

/** Switch project without losing the user's place. Non-project addresses fall
 * back to the target Overview instead of manufacturing an unrelated route. */
export function projectSwitchHref(pathname: string, targetProjectId: string): string {
	const current = projectRouteOf(pathname);
	return current.projectId
		? projectPath(targetProjectId, current.section)
		: projectPath(targetProjectId);
}
