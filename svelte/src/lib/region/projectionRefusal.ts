import * as m from '#lib/paraglide/messages.js';
import { formatNumber } from '#lib/utils.js';

const percent = (share: number) =>
	formatNumber(share, { style: 'percent', minimumFractionDigits: 1, maximumFractionDigits: 1 });

/** Why the server refused the map projection, from the problem's `context`. It sends no
 *  figures for a code that is not one, or for a projection that does not cover the area. */
export function projectionRefusal(context: Record<string, unknown> | undefined): string {
	const { distance_error, limit, accepted_limit, suggested_crs } = context ?? {};
	if (typeof distance_error !== 'number') return m.run_failure_projection_message();
	const said = [
		m.projection_refused_measured({
			error: percent(distance_error),
			limit: percent(limit as number)
		})
	];
	if (suggested_crs) said.push(m.projection_refused_zone({ zone: suggested_crs as string }));
	// The exception would help, and is off.
	const accepted = accepted_limit as number;
	if (distance_error <= accepted && (limit as number) < accepted)
		said.push(m.projection_refused_switch());
	return said.join(' ');
}
