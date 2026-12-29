// The single place the project-scoped URL shape is encoded.
//
// The project id is part of the address, so a deep link and every browser tab name
// their own project.
//
// Registries (nav sections, settings sections, onboarding steps) hold RELATIVE
// slugs and prefix at render, so the id is not threaded through every literal.

import type { PageSlug } from '#lib/settings/registry.js';

/** The project's own root (the Overview), or a section under it, e.g.
 *  `projectPath(id, 'analysis')`. */
export function projectPath(projectId: string, section = ''): string {
	// With no project open there is nothing to scope to; the root route shows the
	// picker, so callers can link there unconditionally.
	if (!projectId) return '/';
	const base = `/projects/${projectId}`;
	return section ? `${base}/${section}` : base;
}

/** The inverse of `projectPath`: the project id and section an address names, or
 *  empty strings when it is not a project route. The decoder lives beside the
 *  encoder so the `/projects/{id}/...` shape stays stated once. */
export function projectRouteOf(pathname: string): { projectId: string; section: string } {
	const parts = pathname.split('/');
	if (parts[1] !== 'projects' || !parts[2]) return { projectId: '', section: '' };
	return { projectId: parts[2], section: parts.slice(3).filter(Boolean).join('/') };
}

/** One of a project's Settings pages. */
export function settingsHref(projectId: string, page: PageSlug): string {
	return projectPath(projectId, `settings/${page}`);
}
