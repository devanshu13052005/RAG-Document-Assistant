-- Reference data: packages. Safe to run in every environment; idempotent.
-- Run with: python -m app.seed packages

INSERT INTO packages (code, name) VALUES
    ('PKG-1', 'Package 1 - Km 0+000 to Km 25+000'),
    ('PKG-2', 'Package 2 - Km 25+000 to Km 52+500')
ON CONFLICT (code) DO NOTHING;
