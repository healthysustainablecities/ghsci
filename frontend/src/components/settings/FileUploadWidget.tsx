import FileUploadInput from '../common/FileUploadInput';

interface FileUploadWidgetProps {
  value?: string;
  onChange: (value: string) => void;
  schema?: any;
  uiSchema?: any;
  formContext?: any;
}

export default function FileUploadWidget({
  value = '',
  onChange,
  schema,
  uiSchema,
  formContext
}: FileUploadWidgetProps) {
  const activeProject = formContext?.activeProject || '';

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

  return (
    <FileUploadInput
      value={value}
      onChange={(v) => {
        markUserInteraction();
        onChange(v);
      }}
      kind={kind}
      accept={accept}
      label={label}
      projectName={activeProject}
      helperText={helperText}
    />
  );
}
