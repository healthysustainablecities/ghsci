import Form from '@rjsf/mui';
import validator from '@rjsf/validator-ajv8';
import { memo } from 'react';

type JsonSchema = Record<string, unknown>;

export interface SettingsFormProps {
  schema: JsonSchema;
  formData: Record<string, unknown> | null;
  onChange: (payload: { formData: Record<string, unknown> }) => void;
  onSubmit?: (payload: { formData: Record<string, unknown> }) => void;
  uiSchema?: Record<string, unknown>;
  fields?: Record<string, unknown>;
  widgets?: Record<string, unknown>;
}

function SettingsFormBase({ schema, formData, onChange, onSubmit, uiSchema, fields, widgets }: SettingsFormProps) {
  return (
    <Form
      schema={schema}
      formData={formData ?? {}}
      validator={validator}
      onChange={onChange}
      onSubmit={onSubmit}
      showErrorList={false}
      noHtml5Validate
      omitExtraData
      uiSchema={{
        'ui:submitButtonOptions': { norender: true },
        ...(uiSchema || {}),
      }}
      fields={fields}
      widgets={widgets}
    />
  );
}

const SettingsForm = memo(SettingsFormBase);
export default SettingsForm;
