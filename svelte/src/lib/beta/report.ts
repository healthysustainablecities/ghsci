// Closed-beta feedback: turn what the app already knows into a prefilled GitHub
// issue, so a tester types the sentence they were already thinking and nothing else.
//
// The payload is ids and already-redacted fields ONLY. The failure path reuses
// `technicalDetails()` verbatim (see `$lib/api/diagnostics`), whose contract is
// that `technical_summary` is a redacted one-liner by construction — a raw worker
// log is deliberately outside the API's exposure boundary and stays there.
import { api } from '$lib/api/client';

const REPO = 'https://github.com/healthysustainablecities/ghsci';

/** Where a tester without a GitHub account reports.
 *
 *  `ghsci` is a PRIVATE repository, so the GitHub path below 404s for anyone who
 *  is not an org member or outside collaborator — which is most of the beta
 *  cohort. A prefilled web form needs no account, works on a machine with no
 *  mail client configured, and lands responses somewhere countable.
 *
 *  Set this to a prefill URL ending in the field parameter, so the diagnostics
 *  can be appended, e.g.
 *  `https://docs.google.com/forms/d/e/<id>/viewform?usp=pp_url&entry.123456789=`
 *
 *  Left empty it falls back to `mailto:`, which works everywhere and is worse in
 *  every other respect: unstructured, no dedupe, and re-filed by hand.
 */
const FEEDBACK_FORM_PREFILL = '';
const FEEDBACK_EMAIL = 'rossano.schifanella@isi.it';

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

/** The no-account path: the same payload, to the form if one is configured and
 *  to email otherwise. Same diagnostics either way — a tester should never be
 *  asked to re-describe what the app already knows. */
export function noAccountReportUrl(diagnostics: string[]): string {
	const body = diagnostics.join('\n');
	if (FEEDBACK_FORM_PREFILL) {
		return FEEDBACK_FORM_PREFILL + encodeURIComponent(body);
	}
	// encodeURIComponent, NOT URLSearchParams: the latter encodes a space as `+`,
	// and mail clients render that literally in a mailto body.
	const prompt = 'What were you doing, what did you expect, what happened instead?';
	const subject = encodeURIComponent('GHSCI beta report');
	const mailBody = encodeURIComponent(`\n\n---\n${prompt}\n\n${body}`);
	return `mailto:${FEEDBACK_EMAIL}?subject=${subject}&body=${mailBody}`;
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
