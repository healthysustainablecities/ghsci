import type { JSONSchema } from '$lib/services/settings';
import { type ProjectConfig } from '$lib/utils/projectConfig';

/**
 * Metadata interface for JSON Schema properties
 */
interface PropertyMetadata {
	type?: string | null;
	title?: string | null;
	description?: string | null;
	default?: unknown;
	enum?: unknown[] | null;
	format?: string | null;
	minimum?: number | null;
	maximum?: number | null;
	pattern?: string | null;
	required?: boolean;
	items?: JSONSchema | null;
}

/**
 * Utility class for working with JSON Schema objects.
 * Provides methods to access schema properties, defaults, and metadata without
 * needing to pass the schema parameter each time.
 */
class SchemaHelper {
	private _schema: JSONSchema | null;

	constructor(schema: JSONSchema | null = null) {
		this._schema = schema;
	}

	/**
	 * Set the schema for this helper instance
	 * @param schema - The JSON schema to use
	 */
	setSchema(schema: JSONSchema | null): void {
		this._schema = schema;
	}

	/**
	 * Get the current schema
	 * @returns The current schema or null if not set
	 */
	getSchema(): JSONSchema | null {
		return this._schema;
	}

	/**
	 * Get the default value for a property
	 * @param propertyName - Name of the property (supports dot notation for nested properties)
	 * @returns Default value or null if not found
	 */
	getDefault(propertyName: string): unknown | null {

        if (!this._schema) return {};

		const propertySchema = this.getPropertySchema(propertyName);
		if (!propertySchema || typeof propertySchema !== 'object') return {};

		return (propertySchema as { default?: unknown }).default ?? {};
	}


	/**
	 * Get a normalized config with all default values from the schema.
	 * Returns a typed ProjectConfig that is ready to use for initializing a new project.
	 *
	 * @returns Normalized ProjectConfig with all defaults applied
	 */
	getDefaultConfig(): ProjectConfig {
        // TODO: Implement this
		// Hard-coded default template for now
		return {
			region: {
				type: 'place',
				place: 'Las Palmas, Spain',
				name: 'Las Palmas'
			},
			osm: {
				type: 'service',
				service_url: 'osmnx'
			},
			population: {
				year: 2020,
				resolution: '3ss',
				type: 'service',
				service_url: 'ghspop'
			},
			pois: {
				type: 'custom',
				tags: {
					amenity: 'restaurant',
					way: 'building, secondary',
					bike: true
				}
			},
			network: {
				network_type: 'walk',
				walk_speed_kmh: 5.0,
				max_travel_time_min: 15,
				max_distance_m: 50,
				type: 'service',
				service_url: 'osmnx'
			},
			raster: {
				cell_size_m: 100,
				origin: 'corner'
			},
			crs: 'EPSG:4326',
			crop_mode: 'auto'
		};
	}

	/**
	 * Get the schema for a specific property
	 * @param propertyName - Name of the property (supports dot notation for nested properties)
	 * @returns Property schema or null if not found
	 */
	getPropertySchema(propertyName: string): JSONSchema | null {
		if (!this._schema || !this._schema.properties) return null;

		const path = propertyName.split('.');
		let current: JSONSchema = this._schema;

		for (const segment of path) {
			if (!current.properties || typeof current.properties !== 'object') return null;
			const next = (current.properties as Record<string, JSONSchema>)[segment];
			if (!next) return null;
			current = next;
		}

		return current;
	}

	/**
	 * Get the type of a property
	 * @param propertyName - Name of the property
	 * @returns Property type or null if not found
	 */
	getPropertyType(propertyName: string): string | null {
		const schema = this.getPropertySchema(propertyName);
		if (!schema || typeof schema !== 'object') return null;
		return (schema as { type?: string }).type ?? null;
	}

	/**
	 * Check if a property is required
	 * @param propertyName - Name of the property
	 * @returns True if required, false otherwise
	 */
	isRequired(propertyName: string): boolean {
		if (!this._schema || !Array.isArray(this._schema.required)) return false;
		return this._schema.required.includes(propertyName);
	}

	/**
	 * Get comprehensive metadata for a property
	 * @param propertyName - Name of the property
	 * @returns Property metadata or null if not found
	 */
	getPropertyMetadata(propertyName: string): PropertyMetadata | null {
		const schema = this.getPropertySchema(propertyName);
		if (!schema || typeof schema !== 'object') return null;

		const propSchema = schema as Record<string, unknown>;
		return {
			type: (propSchema.type as string | null) ?? null,
			title: (propSchema.title as string | null) ?? null,
			description: (propSchema.description as string | null) ?? null,
			default: propSchema.default,
			enum: Array.isArray(propSchema.enum) ? propSchema.enum : null,
			format: (propSchema.format as string | null) ?? null,
			minimum: typeof propSchema.minimum === 'number' ? propSchema.minimum : null,
			maximum: typeof propSchema.maximum === 'number' ? propSchema.maximum : null,
			pattern: (propSchema.pattern as string | null) ?? null,
			required: this.isRequired(propertyName),
			items: (propSchema.items as JSONSchema | null) ?? null
		};
	}

	/**
	 * Get enum values for a property
	 * @param propertyName - Name of the property
	 * @returns Array of enum values or null if property doesn't have enum
	 */
	getValues(propertyName: string): unknown[] | null {
		const metadata = this.getPropertyMetadata(propertyName);
		return metadata?.enum ?? null;
	}

	/**
	 * Get all property names from the schema
	 * @returns Array of property names
	 */
	getAllProperties(): string[] {
		if (!this._schema?.properties || typeof this._schema.properties !== 'object') return [];
		return Object.keys(this._schema.properties);
	}

	/**
	 * Resolve a $ref reference
	 * @param ref - The $ref string (e.g., "#/definitions/TypeName")
	 * @returns Resolved schema or null if not found
	 */
	resolveRef(ref: string): JSONSchema | null {
		if (!this._schema || !ref.startsWith('#/')) return null;

		const path = ref.slice(2).split('/'); // Remove #/ prefix
		let current: unknown = this._schema;

		for (const segment of path) {
			if (typeof current !== 'object' || current === null) return null;
			current = (current as Record<string, unknown>)[segment];
		}

		return typeof current === 'object' && current !== null ? (current as JSONSchema) : null;
	}

	/**
	 * Convert the SchemaHelper to a serializable object
	 * @returns Serializable representation of the SchemaHelper
	 */
	toJSON(): { schema: JSONSchema | null } {
		return {
			schema: this._schema
		};
	}

	/**
	 * Create a SchemaHelper instance from serialized data
	 * @param data - Serialized SchemaHelper data
	 * @returns New SchemaHelper instance
	 */
	static fromJSON(data: { schema: JSONSchema | null }): SchemaHelper {
		const instance = new SchemaHelper();
		instance.setSchema(data.schema);
		return instance;
	}

	/**
	 * Get a serializable representation of this instance
	 * @returns JSON string representation
	 */
	serialize(): string {
		return JSON.stringify(this.toJSON());
	}

	/**
	 * Create a SchemaHelper instance from a serialized string
	 * @param serialized - JSON string representation
	 * @returns New SchemaHelper instance
	 */
	static deserialize(serialized: string): SchemaHelper {
		const data = JSON.parse(serialized);
		return SchemaHelper.fromJSON(data);
	}
}

// Export the class
export { SchemaHelper };

// Export a singleton instance for convenience
export const schemaHelper = new SchemaHelper();

// Export the interface for external use
export type { PropertyMetadata };
