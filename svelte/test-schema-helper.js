// Simple test for SchemaHelper
const { SchemaHelper } = require('./src/lib/utils/schemaUtils.ts');

// Test schema
const testSchema = {
    type: 'object',
    properties: {
        name: { type: 'string', default: 'John Doe' },
        age: { type: 'integer', default: 30 },
        active: { type: 'boolean', default: true },
        service: {
            type: 'string',
            enum: ['file', 'database', 'service']
        }
    },
    required: ['name', 'age']
};

const helper = new SchemaHelper(testSchema);

console.log('All properties:', helper.getAllProperties());
console.log('Name default:', helper.getDefault('name'));
console.log('Service values:', helper.getValues('service'));
console.log('Name required:', helper.isRequired('name'));
console.log('Active required:', helper.isRequired('active'));
