// The credits of a project's published figures (`GET …/attribution`): the
// server's one attribution registry, which the report and the downloads print
// too. The results map's attribution control shows them (`creditHtml`).
import { browser } from '$app/env';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '#lib/api/client.js';
import { queryKeys } from '#lib/api/queryKeys.js';
import { unwrap } from '#lib/api/submit.js';
import type { components } from '#lib/api/schema.js';

export type Credit = components['schemas']['Credit'];

/** `generation` names the published map (the layers manifest's version): one
 *  generation's credits never change, so they never go stale; null = none
 *  published, nothing to credit. 409s while a run holds the project DB. */
export function projectAttributionQuery(
	projectId: () => string,
	generation: () => string | null,
	observeOnly = false
) {
	return createQuery(() => ({
		queryKey: queryKeys.projectAttribution(projectId(), generation() ?? ''),
		enabled: !observeOnly && browser && !!projectId() && !!generation(),
		staleTime: Infinity,
		retry: false,
		queryFn: async () =>
			unwrap(
				await api.GET('/api/v1/projects/{project_id}/attribution', {
					params: { path: { project_id: projectId() } }
				})
			)
	}));
}

const ESCAPES: Record<string, string> = {
	'&': '&amp;',
	'<': '&lt;',
	'>': '&gt;',
	'"': '&quot;',
	"'": '&#39;'
};

function escape(text: string): string {
	return text.replace(/[&<>"']/g, (c) => ESCAPES[c]);
}

function https(url: string | null | undefined): string | null {
	if (!url) return null;
	try {
		return new URL(url).protocol === 'https:' ? url : null;
	} catch {
		return null;
	}
}

function link(text: string, url: string | null | undefined): string {
	const href = https(url);
	return href
		? `<a href="${escape(href)}" target="_blank" rel="noopener noreferrer">${escape(text)}</a>`
		: escape(text);
}

/** One credit as MapLibre's attribution control shows it: its credit line, then
 *  its licence. The control writes its strings as HTML, and a credit's words come
 *  from a project's settings and a public feed catalogue, so every word is
 *  escaped and only an https address becomes a link. A licence that is only an
 *  address reads as `words.licence`. */
export function creditHtml(
	credit: Credit,
	words: { licence: string; licenceNotStated: string }
): string {
	let licence: string;
	if (!credit.licence_stated) licence = escape(words.licenceNotStated);
	else if (credit.licence === credit.licence_url) licence = link(words.licence, credit.licence_url);
	else licence = link(credit.licence, credit.licence_url);
	return `${link(credit.attribution, credit.url)} (${licence})`;
}
