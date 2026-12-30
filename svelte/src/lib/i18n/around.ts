// A sentence with markup inside it (a link, a highlighted word, a code sample)
// stays one message, so its translator can move each placeholder where their
// language puts it; the page renders the text between them.
//
//   {const [before, after] = $derived(around((slot) => m.note({ region: slot })))}
//   {before}<a href={…}>{m.region()}</a>{after}
//
// `npm run i18n` refuses a translation that drops a placeholder.
const MARK = '\u0000';

/** The text and the placeholders `render` fills from `marks`, in the order the
 *  message puts them: `['Past midnight: ', { slot: 'from' }, ' to ', …]`. */
export function slots<K extends string>(
	render: (marks: Record<K, string>) => string,
	names: readonly K[]
): (string | { slot: K })[] {
	const marks = Object.fromEntries(names.map((name, i) => [name, `${MARK}${i}${MARK}`]));
	return render(marks as Record<K, string>)
		.split(new RegExp(`${MARK}(\\d+)${MARK}`))
		.map((part, i) => (i % 2 ? { slot: names[Number(part)] } : part));
}

/** The text on either side of the one placeholder `render` fills. */
export function around(render: (slot: string) => string): [string, string] {
	const [before, , after = ''] = slots(({ slot }) => render(slot), ['slot']);
	return [before as string, after as string];
}
