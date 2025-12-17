import Ajv, { type ErrorObject, type ValidateFunction } from 'ajv';
import * as yaml from 'js-yaml';
import equal from 'fast-deep-equal';

/**
 * Parse a YAML string into a JavaScript object
 * @param yamlString - The YAML string to parse
 * @returns Parsed object or null if parsing fails
 */
export function parseYaml(yamlString: string): object | null {
	try {
		return yaml.load(yamlString) as object;
	} catch {
		return null;
	}
}

/**
 * Convert a JavaScript object to a formatted YAML string
 * @param config - The configuration object to stringify
 * @returns Formatted YAML string
 */
export function stringifyYaml(config: object): string {
	try {
		return yaml.dump(config, {
			indent: 2,
			lineWidth: 120,
			noRefs: true,
			sortKeys: false
		});
	} catch (error) {
		return '';
	}
}

/**
 * Validate YAML content against a JSON schema
 * @param yamlString - The YAML string to validate
 * @param schema - The JSON schema to validate against
 * @returns Validation result with valid flag and errors
 */
export function validateYamlConfig(
	yamlString: string,
	schema: object
): { valid: boolean; errors?: string[] } {
	try {
		// Parse YAML first
		const parsed = parseYaml(yamlString);
		if (parsed === null) {
			const syntaxError = getYamlSyntaxError(yamlString);
			return { valid: false, errors: [syntaxError?.message || 'Invalid YAML syntax'] };
		}

		// Validate against schema (relax strict to ignore OpenAPI-only keywords like discriminator)
		const ajv = new Ajv({ allErrors: true, strict: false });
		const validate = ajv.compile(schema);
		const valid = validate(parsed);

		if (valid) {
			return { valid: true };
		} else {
			const errors = humanizeAjvErrors(validate, schema) || ['Unknown validation error'];
			return { valid: false, errors };
		}
	} catch (error) {
		return {
			valid: false,
			errors: [`Validation error: ${error instanceof Error ? error.message : 'Unknown error'}`]
		};
	}
}

/**
 * Check if a YAML string is valid (syntax only)
 * @param yamlString - The YAML string to check
 * @returns True if YAML syntax is valid
 */
export function isValidYaml(yamlString: string): boolean {
	return parseYaml(yamlString) !== null;
}

export interface YamlErrorDetail {
	line: number;
	column: number;
	reason: string;
	message: string;
}

/**
 * Return detailed YAML syntax error (line/column) or null if valid.
 */
export function getYamlSyntaxError(yamlString: string): YamlErrorDetail | null {
	try {
		yaml.load(yamlString);
		return null;
	} catch (err: unknown) {
		const mark =
			typeof err === 'object' && err !== null && 'mark' in err
				? (err as { mark?: { line?: number; column?: number } }).mark
				: undefined;
		const reason =
			typeof err === 'object' && err !== null && 'reason' in err
				? String((err as { reason?: unknown }).reason)
				: err instanceof Error
					? err.message
					: 'Invalid YAML syntax';
		const line = ((mark?.line ?? 0) as number) + 1;
		const column = ((mark?.column ?? 0) as number) + 1;
		const message = `Line ${line}, Column ${column}: ${reason}`;
		return { line, column, reason, message };
	}
}

/**
 * Deep equality comparison for change detection
 * @param a - First value to compare
 * @param b - Second value to compare
 * @returns True if values are deeply equal
 */
export function deepEqual(a: unknown, b: unknown): boolean {
	return equal(a, b);
}

function humanizeAjvErrors(validate: ValidateFunction, schema: unknown): string[] | null {
	const errs = (validate.errors as ErrorObject[] | null) ?? null;
	if (!errs || errs.length === 0) return null;

	// Priority for keywords: prefer specific field problems over structural oneOf
	const priority: Record<string, number> = {
		enum: 100,
		required: 90,
		type: 80,
		const: 70,
		pattern: 60,
		minimum: 60,
		maximum: 60,
		oneOf: 10,
		anyOf: 10,
		allOf: 10
	};

	const msgFor = (err: ErrorObject): string => {
		const path = err.instancePath && err.instancePath !== '' ? err.instancePath : 'root';
		switch (err.keyword) {
			case 'enum': {
				const allowed = (err.params as Record<string, unknown>)?.allowedValues as
					| unknown[]
					| undefined;
				return allowed && allowed.length
					? `${path}: must be one of: ${allowed.join(', ')}`
					: `${path}: ${err.message}`;
			}
			case 'const': {
				const allowed = (err.params as Record<string, unknown>)?.allowedValue as unknown;
				return allowed !== undefined
					? `${path}: must be '${String(allowed)}'`
					: `${path}: ${err.message}`;
			}
			case 'oneOf': {
				const types = extractDiscriminatorTypes(schema, path);
				return types && types.length
					? `${path}: must match one of: ${types.join(', ')}`
					: `${path}: ${err.message}`;
			}
			case 'required': {
				const missing = (err.params as Record<string, unknown>)?.missingProperty as
					| string
					| undefined;
				return missing
					? `${path}: missing required property '${missing}'`
					: `${path}: ${err.message}`;
			}
			case 'type': {
				const expected = (err.params as Record<string, unknown>)?.type as string | undefined;
				return expected ? `${path}: expected ${expected}` : `${path}: ${err.message}`;
			}
			default:
				return `${path}: ${err.message}`;
		}
	};

	// Group by top-level segment (e.g., '/population') and filter noise
	const byGroup = new Map<string, ErrorObject[]>();
	for (const e of errs) {
		const seg = (e.instancePath || '').split('/').filter(Boolean)[0] || 'root';
		const arr = byGroup.get(seg) || [];
		arr.push(e);
		byGroup.set(seg, arr);
	}

	const results: string[] = [];
	for (const [, group] of byGroup) {
		// If there are non-oneOf errors, drop oneOf/anyOf noise
		const hasSpecific = group.some((e) => (priority[e.keyword] || 0) > 10);
		let filtered = hasSpecific ? group.filter((e) => (priority[e.keyword] || 0) > 10) : group;
		// Additional suppression: drop branch-const errors on '/.../type' if there are other specific errors in the same group
		const hasNonTypeSpecific = filtered.some(
			(e) => (priority[e.keyword] || 0) > 10 && !e.instancePath.endsWith('/type')
		);
		if (hasNonTypeSpecific) {
			filtered = filtered.filter((e) => !e.instancePath.endsWith('/type'));
		}

		// Keep only deepest paths (most specific)
		const depths = filtered.map((e) => (e.instancePath || '').split('/').filter(Boolean).length);
		const maxDepth = depths.length ? Math.max(...depths) : 0;
		const deepest = filtered.filter(
			(e) => (e.instancePath || '').split('/').filter(Boolean).length === maxDepth
		);

		// From deepest set, keep only highest-priority keyword(s)
		const maxPri = deepest.reduce((acc, e) => Math.max(acc, priority[e.keyword] || 0), 0);
		const top = deepest.filter((e) => (priority[e.keyword] || 0) === maxPri);

		// Sort stable by path for determinism
		top.sort((a, b) => (a.instancePath || '').localeCompare(b.instancePath || ''));

		for (const e of top) {
			results.push(msgFor(e));
		}
	}

	// De-duplicate and limit to a few actionable messages
	const unique = Array.from(new Set(results));
	return unique.slice(0, 5);
}

function extractDiscriminatorTypes(schema: unknown, atPath: string): string[] {
	const s = schema as { properties?: Record<string, unknown> };
	const seg = atPath.replace(/^\//, '').split('/')[0] || undefined;
	const node = seg ? (s.properties?.[seg] as { oneOf?: unknown[] } | undefined) : undefined;
	const oneOf = Array.isArray(node?.oneOf)
		? (node?.oneOf as Array<Record<string, unknown>>)
		: undefined;
	if (!oneOf) return [];
	const types: string[] = [];
	for (const variant of oneOf) {
		const props = variant?.properties as Record<string, unknown> | undefined;
		const t =
			props && typeof props.type === 'object' && props.type !== null
				? (props.type as { const?: unknown }).const
				: undefined;
		if (typeof t === 'string') types.push(t);
	}
	return types;
}
