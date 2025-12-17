export interface DataSourceValue {
	type: 'service' | 'file';
	service_url?: string;
	file?: File;
	[key: string]: unknown; // For additional fields like year, resolution, network_type, etc.
}
