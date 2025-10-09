import FileUploadWidget from './FileUploadWidget';
import OsmField from './OsmField';
import { PoisField } from './PoisField';
import PopulationField from './PopulationField';
import RegionSelector from './RegionSelector';

// Central registry of reusable rjsf fields/widgets
export const fieldsRegistry = {
  RegionSelector,
  OsmField,
  FileUploadWidget,
  PopulationField,
  PoisField,
} as const;

export type FieldsRegistry = typeof fieldsRegistry;
