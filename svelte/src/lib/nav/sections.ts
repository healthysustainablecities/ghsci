import * as m from '#lib/paraglide/messages.js';
import { projectPath, projectRouteOf } from './paths';

/** The four durable project intents: labels, and paths relative to `/projects/{id}`. */
const projectSections = [
	{ id: 'overview', label: m.topbar_overview, path: '' },
	{ id: 'analysis', label: m.topbar_analysis, path: 'analysis' },
	{ id: 'data', label: m.topbar_data, path: 'data' },
	{ id: 'settings', label: m.topbar_settings, path: 'settings/general' }
] as const;

type ProjectSectionId = (typeof projectSections)[number]['id'];

/** The page a path belongs to: whole segments, so no page matches another's prefix. */
const topLevel = (path: string): string => path.split('/')[0];

/** The project's pages, in the top bar's order. Settings is the bar's gear. */
export const projectTabs = projectSections.filter(({ id }) => id !== 'settings');

export function projectSectionHref(projectId: string, id: ProjectSectionId): string {
	return projectPath(projectId, projectSections.find((section) => section.id === id)!.path);
}

export function activeProjectSection(pathname: string, projectId: string): ProjectSectionId | null {
	const route = projectRouteOf(pathname);
	if (!projectId || route.projectId !== projectId) return null;
	const page = topLevel(route.section);
	return projectSections.find(({ path }) => topLevel(path) === page)?.id ?? null;
}

/** Switch project without losing the user's place. Non-project addresses fall
 * back to the target Overview instead of manufacturing an unrelated route. */
export function projectSwitchHref(pathname: string, targetProjectId: string): string {
	return projectPath(targetProjectId, projectRouteOf(pathname).section);
}
