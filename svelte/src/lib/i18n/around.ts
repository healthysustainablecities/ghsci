// A sentence with one piece of markup inside it (a link, a highlighted word) stays
// one message, so its translator can move the placeholder where their language
// puts it; the page renders what comes before and after.
//
//   {@const [before, after] = around((slot) => m.note({ region: slot }))}
//   {before}<a href={…}>{m.region()}</a>{after}
//
// `npm run i18n` refuses a translation that drops the placeholder.
const SLOT = '\u0000';

/** The text on either side of the placeholder `render` fills with its argument. */
export function around(render: (slot: string) => string): [string, string] {
	const [before, after = ''] = render(SLOT).split(SLOT);
	return [before, after];
}
