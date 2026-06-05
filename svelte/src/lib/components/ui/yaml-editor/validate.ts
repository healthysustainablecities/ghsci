// Parse + schema-validate YAML text. Pure (no CodeMirror), so it's unit-tested
// directly and the `YamlEditor` component is thin glue over it. Client-side
// validation is advisory (instant inline feedback over the SAME served JSON
// Schema) — the server Pydantic model stays the authoritative validator.
import jsyaml from 'js-yaml';
import Ajv2020, { type ValidateFunction } from 'ajv/dist/2020';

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

/** Compile a JSON Schema (2020-12) into an ajv validator. `strict:false` so
 *  Pydantic's `discriminator`/unknown formats don't trip ajv (the server
 *  enforces those); `allErrors` so the panel can show every problem at once. */
export function makeValidator(schema: object): ValidateFunction {
	const ajv = new Ajv2020({ allErrors: true, strict: false });
	return ajv.compile(schema);
}

/** Dump a value to block-style YAML (no anchors, no line wrapping) — the editor's
 *  display form of the draft, matching the backend's diff-friendly conventions. */
export function toYaml(value: unknown): string {
	return jsyaml.dump(value, { sortKeys: false, noRefs: true, lineWidth: -1 });
}

export function evaluateYaml(text: string, validate?: ValidateFunction | null): YamlResult {
	let value: unknown;
	try {
		value = text.trim() ? jsyaml.load(text) : undefined;
	} catch (e) {
		return {
			value: undefined,
			valid: false,
			errors: [{ path: '', message: (e as Error).message }],
			parseError: true
		};
	}
	if (!validate) return { value, valid: true, errors: [], parseError: false };
	const ok = validate(value) as boolean;
	const errors: YamlIssue[] = ok
		? []
		: (validate.errors ?? []).map((err) => ({
				path: err.instancePath || '/',
				message: err.message ?? ''
			}));
	return { value, valid: ok, errors, parseError: false };
}
