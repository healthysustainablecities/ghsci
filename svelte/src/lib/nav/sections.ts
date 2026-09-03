import { projectPath, projectRouteOf } from './paths';

export type ProjectSectionId = 'overview' | 'analysis' | 'data' | 'settings';

export type ProjectSection = {
	id: ProjectSectionId;
	label: string;
	/** Path relative to `/projects/{id}`. */
	path: string;
	/** Top-level route segment used for boundary-safe active matching. */
	match: string;
	/** This destination already states workflow activity and must not duplicate
	 * the global run badge. */
	statesWorkflow: boolean;
};

/** The four durable project intents. Labels, paths and activity ownership live
 * here even when a surface deliberately renders only a subset of them. */
export const projectSections = [
	{ id: 'overview', label: 'Overview', path: '', match: '', statesWorkflow: true },
	{ id: 'analysis', label: 'Analysis', path: 'analysis', match: 'analysis', statesWorkflow: true },
	{ id: 'data', label: 'Data', path: 'data', match: 'data', statesWorkflow: false },
	{
		id: 'settings',
		label: 'Settings',
		path: 'settings/general',
		match: 'settings',
		statesWorkflow: false
	}
] as const satisfies readonly ProjectSection[];

export function projectSection(id: ProjectSectionId): ProjectSection {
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

export function projectSectionStatesWorkflow(pathname: string, projectId: string): boolean {
	const active = activeProjectSection(pathname, projectId);
	return active ? projectSection(active).statesWorkflow : false;
}
