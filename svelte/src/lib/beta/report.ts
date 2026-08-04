// Closed-beta feedback: turn what the app already knows into a prefilled GitHub
// issue, so a tester types the sentence they were already thinking and nothing else.
//
// The payload is ids and already-redacted fields ONLY. The failure path reuses
// `technicalDetails()` verbatim (see `$lib/api/diagnostics`), whose contract is
// that `technical_summary` is a redacted one-liner by construction — a raw worker
// log is deliberately outside the API's exposure boundary and stays there.
import { api } from '$lib/api/client';

const REPO = 'https://github.com/healthysustainablecities/ghsci';

/** Issue-form field ids in `.github/ISSUE_TEMPLATE/beta-report.yml`. GitHub maps
 *  query parameters onto them by id, which is what prefills the form. */
export function betaReportUrl(diagnostics: string[]): string {
	const params = new URLSearchParams({
		template: 'beta-report.yml',
		labels: 'beta',
		diagnostics: diagnostics.join('\n')
	});
	return `${REPO}/issues/new?${params}`;
}

/** The deployed revision, from the one endpoint that is the authority for it.
 *  Never blocks a report: an unreachable API is exactly when someone reports. */
async function codeVersion(): Promise<string> {
	try {
		const { data } = await api.GET('/api/v1/health');
		return data?.code_version ?? 'unknown';
	} catch {
		return 'unreachable';
	}
}

/** Context for a report raised from anywhere but a failed run — there is no
 *  incident to read, so `code_version` is fetched rather than carried. */
export async function contextDetails(
	route: string | null,
	projectId: string | null
): Promise<string[]> {
	const lines = [`Page: ${route ?? 'unknown'}`];
	if (projectId) lines.push(`Project: ${projectId}`);
	lines.push(`GHSCI: ${await codeVersion()}`);
	lines.push(`Browser: ${navigator.userAgent}`);
	lines.push(`Time: ${new Date().toISOString()}`);
	return lines;
}
