-- Migration to create projects table
CREATE TABLE IF NOT EXISTS projects (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR(255) UNIQUE NOT NULL,
    description TEXT,
    region JSON NOT NULL,
    indicators JSON NOT NULL DEFAULT '[]',
    tags JSON DEFAULT '[]',
    metadata JSON DEFAULT '{}',
    parameters JSON DEFAULT '{}',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);
