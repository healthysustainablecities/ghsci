// Closed-beta feedback: turn what the app already knows into a prefilled GitHub
// issue, so a tester types the sentence they were already thinking and nothing else.
//
// The payload is ids and already-redacted fields ONLY. The failure path reuses
// `technicalDetails()` verbatim (see `#lib/api/diagnostics.js`), whose contract is
// that `technical_summary` is a redacted one-liner by construction — a raw worker
// log is deliberately outside the API's exposure boundary and stays there.
import { api } from '#lib/api/client.js';

const REPO = 'https://github.com/healthysustainablecities/ghsci';

/** Where a tester without a GitHub account reports.
 *
 *  `ghsci` is a PRIVATE repository, so the GitHub path below 404s for anyone who
 *  is not an org member or outside collaborator — which is most of the beta
 *  cohort. Email needs no account, survives the app being down, and takes a
 *  screenshot as an attachment. It costs a manual re-file per report, which at
 *  this cohort size is cheaper than any form to stand up and keep. The
 *  accessibility statement names it too, as its contact for a barrier.
 */
export const FEEDBACK_EMAIL = 'rossano.schifanella@unito.it';

/** The email body asks for the same things as `beta-report.yml`, in the same
 *  order, so reports arriving by either channel are comparable and triageable
 *  without a follow-up round trip. Expected-vs-actual and reproducibility are
 *  what separate a report that can be fixed from one that can only be filed. */
const MAIL_TEMPLATE = [
	'Please keep the headings below, and send one problem per message.',
	'',
	'Type of report — bug / confusion / missing / methodology / idea:',
	'',
	'What you were trying to do — the goal, not the clicks:',
	'',
	'What you expected to happen:',
	'',
	'What happened instead — quote any error message exactly:',
	'',
	'Does it happen again when you retry — yes / no / did not try:',
	'',
	'Impact — blocked me / slowed me down / annoyed me / not a problem:',
	'',
	'Attach a screenshot if the problem is something you could see.',
	''
].join('\n');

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

/** The no-account path: the same payload as the GitHub route, by email. A tester
 *  should never be asked to re-describe what the app already knows. */
export function emailReportUrl(diagnostics: string[]): string {
	// encodeURIComponent, NOT URLSearchParams: the latter encodes a space as `+`,
	// and mail clients render that literally in a mailto body.
	const subject = encodeURIComponent('[beta] replace this with a one-line summary');
	const body = encodeURIComponent(
		`${MAIL_TEMPLATE}\n--- Diagnostics: filled in by the app, please leave as they are ---\n${diagnostics.join('\n')}\n`
	);
	return `mailto:${FEEDBACK_EMAIL}?subject=${subject}&body=${body}`;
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
