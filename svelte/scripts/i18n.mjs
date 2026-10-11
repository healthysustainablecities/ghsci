// The app's message catalogue: is it sound, and how far is each language?
//
//   node scripts/i18n.mjs        prints each language's coverage, then any
//                                problem; exits 1 when there is one.
//
// A language's translations live in messages/<tag>.json. Whether a native
// speaker has approved each one lives beside it, in messages/<tag>.review.json
// (`{ "key": "approved" | "draft" }`; a translated key with no entry is a draft).
// The status `src/ghsci/i18n/languages.json` declares must be one the reviews
// support (the language study's D8):
//
//   preview  anything, including no translations at all;
//   beta     at least 80% of the English messages approved;
//   stable   every English message approved.
//
// ponytail: beta gates on overall approval only; a high-priority subset
// (navigation, errors, indicator names) joins the gate when the first language
// nears beta.
//
// `scripts/i18n.test.mjs` runs these checks on every CI run (`node --test`).
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = fileURLToPath(new URL('..', import.meta.url));
const RANK = { preview: 0, beta: 1, stable: 2 };
const PLACEHOLDER = /\{(\w+)\}/g;

const readJson = (path) => JSON.parse(readFileSync(path, 'utf-8'));
const messagesOf = (raw) =>
	Object.fromEntries(Object.entries(raw).filter(([key]) => !key.startsWith('$')));

/** The catalogue as files on disk: the languages and their status, each
 *  language's messages and reviews, and the source the messages are used in. */
export function loadCatalogue(root = ROOT) {
	const settings = readJson(join(root, 'project.inlang/settings.json'));
	const languages = readJson(join(root, '../src/ghsci/i18n/languages.json'));
	const messages = {};
	const reviews = {};
	for (const tag of settings.locales) {
		const file = join(root, `messages/${tag}.json`);
		messages[tag] = existsSync(file) ? messagesOf(readJson(file)) : null;
		const review = join(root, `messages/${tag}.review.json`);
		reviews[tag] = existsSync(review) ? messagesOf(readJson(review)) : {};
	}
	return {
		base: settings.baseLocale,
		locales: settings.locales,
		languages,
		messages,
		reviews,
		source: sourceText(join(root, 'src'))
	};
}

function sourceText(dir) {
	let text = '';
	for (const name of readdirSync(dir)) {
		const path = join(dir, name);
		if (name === 'paraglide') continue; // generated from the messages
		if (statSync(path).isDirectory()) text += sourceText(path);
		else if (/\.(svelte|ts|js)$/.test(name)) text += readFileSync(path, 'utf-8');
	}
	return text;
}

// A message is a string or, for plurals, inlang variants; its placeholders are
// the ones any variant uses.
const placeholders = (message) =>
	[...new Set([...JSON.stringify(message).matchAll(PLACEHOLDER)].map((m) => m[1]))].sort().join();

/** One language's coverage of the English messages, and the status it may claim. */
export function coverage(catalogue, tag) {
	const base = catalogue.messages[catalogue.base] ?? {};
	const keys = Object.keys(base);
	const own = catalogue.messages[tag] ?? {};
	const review = catalogue.reviews[tag] ?? {};
	const translated = keys.filter((key) => key in own);
	const approved =
		tag === catalogue.base ? keys : translated.filter((key) => review[key] === 'approved');
	const share = keys.length ? approved.length / keys.length : 1;
	return {
		total: keys.length,
		translated: tag === catalogue.base ? keys.length : translated.length,
		approved: approved.length,
		qualifies: share === 1 ? 'stable' : share >= 0.8 ? 'beta' : 'preview'
	};
}

/** Everything wrong with the catalogue, as sentences; empty when it is sound. */
export function problems(catalogue) {
	const found = [];
	const { base, locales, languages, messages, reviews } = catalogue;
	const tags = languages.map((language) => language.tag);
	if (tags.join() !== locales.join())
		found.push(`languages.json (${tags}) and project.inlang locales (${locales}) differ`);

	const english = messages[base] ?? {};
	for (const tag of locales) {
		const own = messages[tag];
		if (own === null) {
			found.push(`messages/${tag}.json is missing`);
			continue;
		}
		for (const [key, text] of Object.entries(own)) {
			if (!(key in english)) found.push(`${tag}: "${key}" is not an English message`);
			else if (placeholders(text) !== placeholders(english[key]))
				found.push(
					`${tag}: "${key}" has placeholders {${placeholders(text)}}, English {${placeholders(english[key])}}`
				);
		}
		for (const [key, state] of Object.entries(reviews[tag])) {
			if (!(key in own)) found.push(`${tag}.review.json: "${key}" has no translation`);
			if (state !== 'approved' && state !== 'draft')
				found.push(`${tag}.review.json: "${key}" is "${state}", not approved or draft`);
		}
	}
	for (const language of languages) {
		if (!(language.status in RANK)) {
			found.push(`${language.tag}: unknown status "${language.status}"`);
			continue;
		}
		const { qualifies } = coverage(catalogue, language.tag);
		if (RANK[language.status] > RANK[qualifies])
			found.push(
				`${language.tag} is declared ${language.status} but its reviews only support ${qualifies}`
			);
	}
	for (const key of Object.keys(english)) {
		if (!new RegExp(`\\b${key}\\b`).test(catalogue.source)) found.push(`"${key}" is never used`);
	}
	return found;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
	const catalogue = loadCatalogue();
	for (const language of catalogue.languages) {
		const c = coverage(catalogue, language.tag);
		console.log(
			`${language.tag.padEnd(8)} ${language.status.padEnd(8)} ${c.approved}/${c.total} approved, ${c.translated} translated (qualifies: ${c.qualifies})`
		);
	}
	const found = problems(catalogue);
	for (const problem of found) console.error(`problem: ${problem}`);
	process.exit(found.length ? 1 : 0);
}
