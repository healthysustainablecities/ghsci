// Parse + schema-validate YAML text. Pure (no CodeMirror), so it's unit-tested
// directly and the `YamlEditor` component is thin glue over it. Client-side
// validation is advisory (instant inline feedback over the SAME served JSON
// Schema) — the server Pydantic model stays the authoritative validator.
import { CORE_SCHEMA, loadAll, mergeTag } from 'js-yaml';
import { Validator } from '@cfworker/json-schema';

// js-yaml 5 parses plain YAML 1.2 core by default. Project configs are written
// for PyYAML, which merges `<<` keys, so the merge tag goes back in. The rest
// stays YAML 1.2 core, as js-yaml 4's default was, except that a date-like
// scalar now stays the string it is written as instead of becoming a Date the
// JSON draft cannot hold.
const SCHEMA = CORE_SCHEMA.withTags(mergeTag);

/** A single problem: a JSON-pointer `path` into the config (`''`/`/` = root) and
 *  a human message. Structured (not pre-formatted) so the host can group by
 *  section — e.g. collapse a discriminated-union's many branch errors into one. */
export type YamlIssue = { path: string; message: string };

export type YamlResult = {
	/** Parsed value (undefined when the YAML itself failed to parse). */
	value: unknown;
	/** True only when the YAML parses AND (if a validator is given) the schema passes. */
	valid: boolean;
	/** One parse error, or the schema violations. */
	errors: YamlIssue[];
	/** True when the text itself couldn't be parsed (vs. a schema violation). */
	parseError: boolean;
};

/** Build a JSON Schema (2020-12) validator.
 *
 *  Deliberately NOT ajv: ajv compiles a schema to source and calls `new Function`,
 *  which the app's CSP (`script-src 'self'`, no `'unsafe-eval'`) blocks — it threw
 *  on every real page load while passing in vitest, which applies no CSP. cfworker
 *  interprets the schema instead, so there is no codegen to block. Slower, and the
 *  server's Pydantic model stays authoritative, so that trade is free here.
 *
 *  Both non-default arguments matter:
 *  - `'2020-12'` because the served document carries no `$schema` key, so nothing
 *    can infer the dialect, and the default is 2019-09.
 *  - `shortCircuit: false` for ajv's old `allErrors` behaviour — the host groups
 *    every violation into "N sections to complete", which one error can't do. */
export function makeValidator(schema: object): Validator {
	return new Validator(schema as ConstructorParameters<typeof Validator>[0], '2020-12', false);
}

/** cfworker reports `instanceLocation` as a `#`-prefixed JSON pointer (`#/region/kind`).
 *  Consumers — `settingsGuideForConfigPath` — split on `/` after stripping a leading
 *  `/` only, so a surviving `#` would send EVERY issue to the fallback guide. */
function pathOf(instanceLocation: string): string {
	return instanceLocation.replace(/^#/, '') || '/';
}

export function evaluateYaml(text: string, validate?: Validator | null): YamlResult {
	let value: unknown;
	try {
		// `loadAll`, not `load`: js-yaml 5's `load` throws on a document that is
		// empty or only comments, which the editor reads as "nothing yet".
		const documents = loadAll(text, { schema: SCHEMA });
		if (documents.length > 1) {
			throw new Error('expected a single document in the stream, but found more');
		}
		value = documents[0];
	} catch (e) {
		return {
			value: undefined,
			valid: false,
			errors: [{ path: '', message: (e as Error).message }],
			parseError: true
		};
	}
	if (!validate) return { value, valid: true, errors: [], parseError: false };
	const result = validate.validate(value);
	// `unit.error` is cfworker's message field — there is no `message`.
	const errors: YamlIssue[] = result.errors.map((unit) => ({
		path: pathOf(unit.instanceLocation),
		message: unit.error
	}));
	return { value, valid: result.valid, errors, parseError: false };
}
