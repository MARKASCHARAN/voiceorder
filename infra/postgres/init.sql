-- Create the dedicated database for Arize Phoenix telemetry alongside voiceorder
SELECT 'CREATE DATABASE phoenix'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'phoenix')\gexec

