import FileUploadInput from '../common/FileUploadInput';

interface FileUploadWidgetProps {
  // When used as a widget, RJSF provides `value`
  value?: string;
  // When used as a field, RJSF provides `formData` for the current property
  formData?: any;
  onChange: (value: string) => void;
  schema?: any;
  uiSchema?: any;
  formContext?: any;
}

export default function FileUploadWidget({
  value,
  formData,
  onChange,
  schema,
  uiSchema: _uiSchema,
  formContext,
}: FileUploadWidgetProps) {
  const activeProject = formContext?.activeProject || '';
  const currentValue: string = (value ?? (typeof formData === 'string' ? formData : '')) || '';

  try {
    // eslint-disable-next-line no-console
    console.debug('[FileUploadWidget] value/formData', { value, formData: formData ?? null, currentValue, fieldTitle: schema?.title });
  } catch {}

  // Helper to mark user interaction
  const markUserInteraction = () => {
    if (formContext?.setUserInteracted) formContext.setUserInteracted();
  };

  // Determine kind and accept based on the field path
  const getFieldConfig = () => {
    // This would need to be passed from the parent or determined by field name
    // For now, we'll use a simple mapping based on common patterns
    if (schema?.title?.toLowerCase().includes('osm') && schema?.title?.toLowerCase().includes('extract')) {
      return { kind: 'osm' as const, accept: '.pbf,.osm.pbf' };
    }
    if (schema?.title?.toLowerCase().includes('poi') || schema?.title?.toLowerCase().includes('pois')) {
      return { kind: 'pois' as const, accept: '.csv' };
    }
    if (schema?.title?.toLowerCase().includes('population') || schema?.title?.toLowerCase().includes('raster')) {
      return { kind: 'population' as const, accept: '.tif,.tiff' };
    }
    // Default fallback
    return { kind: 'region' as const, accept: '.geojson,.gpkg,.parquet,.json' };
  };

  const { kind, accept } = getFieldConfig();
  const label = schema?.title || 'File';
  const helperText = schema?.description || 'Select a file';
  const allowedExtensions = accept.split(',').map((s: string) => s.trim());

  return (
    <FileUploadInput
      value={currentValue}
      onChange={(v) => {
        markUserInteraction();
        const trimmed = (v ?? '').toString().trim();
        onChange(trimmed === '' ? (undefined as unknown as string) : v);
      }}
      kind={kind}
      accept={accept}
      allowedExtensions={allowedExtensions}
      label={label}
      projectName={activeProject}
      helperText={helperText}
    />
  );
}
