// The single place the project-scoped URL shape is encoded.
//
// Routes used to be flat (`/analysis`, `/settings/region`) with the open project
// held only in a store + a localStorage pointer. That made every deep link and
// every second browser tab ambiguous: two tabs on two projects fought over one
// pointer, and a pasted URL opened whichever project the store happened to hold.
// The project id is part of the address now, so a URL means one thing.
//
// Registries (nav sections, settings sections, onboarding steps) hold RELATIVE
// slugs and prefix at render — otherwise the id would have to be threaded through
// every literal, which is exactly the ~98-literal sprawl this replaces.

/** The project's own root — the Overview. */
export function projectPath(projectId: string): string;
/** A section under the project, e.g. `projectPath(id, 'analysis')`. */
export function projectPath(projectId: string, section: string): string;
export function projectPath(projectId: string, section?: string): string {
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

/** The route for a settings section within a project. */
export function settingsHref(projectId: string, slug: string): string {
	return projectPath(projectId, `settings/${slug}`);
}

/** A settings section path RELATIVE to the project root. Used by pure modules
 *  (e.g. readiness guidance) that must not depend on which project is open; the
 *  consumer prefixes with `projectPath`. */
export function relativeSettingsPath(slug: string): string {
	return `settings/${slug}`;
}
